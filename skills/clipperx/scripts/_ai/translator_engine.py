"""Unified subtitle translation engine (Hy-MT3 GGUF, HY-MT1.5, OpenAI-compat, DeepL, Google, apply, local, mock)."""
from __future__ import annotations

import gc
import hashlib
import json
import os
import re
import sqlite3
from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from _common.dialects import resolve_dialect
from _common.io_guard import cache_dir


LANG_NAMES = {
    "zh": "Simplified Chinese",
    "zh-cn": "Simplified Chinese",
    "zh-tw": "Traditional Chinese",
    "zh-hk": "Cantonese / Traditional Chinese",
    "yue": "Cantonese",
    "en": "English",
    "ja": "Japanese",
    "ko": "Korean",
    "fr": "French",
    "de": "German",
    "es": "Spanish",
    "bo": "Tibetan",
    "ug": "Uyghur",
    "kk": "Kazakh",
    "mn": "Mongolian",
}


def resolve_target_label(target_lang: str, dialect: Optional[str] = None) -> str:
    """Resolve canonical target language/dialect prompt description."""
    d_spec = resolve_dialect(dialect) if dialect else resolve_dialect(target_lang)
    if dialect and d_spec:
        return f"{d_spec['display_en']} ({d_spec['display_zh']})"
    key = target_lang.strip().lower()
    if key in LANG_NAMES:
        return LANG_NAMES[key]
    if d_spec:
        return f"{d_spec['display_en']} ({d_spec['display_zh']})"
    return target_lang


def _glossary_signature(glossary: Optional[Dict[str, str]]) -> str:
    if not glossary:
        return ""
    raw = json.dumps(glossary, sort_keys=True, ensure_ascii=False)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


class _CueTranslationCache:
    """Persistent per-cue SQLite cache to skip re-translating unchanged subtitle lines."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.path = db_path or (cache_dir("translate") / "cue_cache.sqlite3")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.path))
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS translations ("
            "cache_key TEXT PRIMARY KEY, translated TEXT NOT NULL)"
        )
        self._conn.commit()

    @staticmethod
    def make_key(backend: str, model: str, target_key: str, glossary_sig: str, text: str) -> str:
        payload = f"{backend}\0{model}\0{target_key}\0{glossary_sig}\0{text}"
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def get_many(self, keys: List[str]) -> Dict[str, str]:
        if not keys:
            return {}
        found: Dict[str, str] = {}
        chunk = 400
        for i in range(0, len(keys), chunk):
            sub = keys[i : i + chunk]
            placeholders = ",".join("?" for _ in sub)
            rows = self._conn.execute(
                f"SELECT cache_key, translated FROM translations WHERE cache_key IN ({placeholders})",
                sub,
            ).fetchall()
            for k, v in rows:
                found[str(k)] = str(v)
        return found

    def put_many(self, items: List[Tuple[str, str]]) -> None:
        if not items:
            return
        self._conn.executemany(
            "INSERT OR REPLACE INTO translations (cache_key, translated) VALUES (?, ?)",
            items,
        )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()


def _parse_numbered_lines(content: str) -> Dict[int, str]:
    parsed: Dict[int, str] = {}
    for line in content.splitlines():
        m = re.match(r"^\s*(?:\[(\d+)\]|(\d+)[.、:：])\s*(.+)$", line)
        if m:
            idx = int(m.group(1) or m.group(2))
            parsed[idx] = m.group(3).strip()
    return parsed


def _run_chunked_translation(
    texts: List[str],
    chunk_size: int,
    translate_chunk_fn: Callable[[List[str]], List[str]],
    *,
    max_workers: int = 1,
) -> List[str]:
    if not texts:
        return []
    csize = max(1, int(chunk_size))
    chunks = [texts[i : i + csize] for i in range(0, len(texts), csize)]
    if max_workers > 1 and len(chunks) > 1:
        with ThreadPoolExecutor(max_workers=min(max_workers, len(chunks))) as pool:
            results = list(pool.map(translate_chunk_fn, chunks))
    else:
        results = [translate_chunk_fn(ch) for ch in chunks]
    merged: List[str] = []
    for part in results:
        merged.extend(part)
    return merged


class BaseTranslator(ABC):
    name: str = "base"
    cacheable: bool = True

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        self.config = config or {}

    def model_identifier(self) -> str:
        return str(self.config.get("model") or self.name)

    @abstractmethod
    def _translate_uncached(
        self,
        texts: List[str],
        *,
        source_lang: str = "auto",
        target_lang: str = "zh",
        dialect: Optional[str] = None,
        glossary: Optional[Dict[str, str]] = None,
    ) -> List[str]:
        ...

    def translate_batch(
        self,
        texts: List[str],
        *,
        source_lang: str = "auto",
        target_lang: str = "zh",
        dialect: Optional[str] = None,
        glossary: Optional[Dict[str, str]] = None,
        use_cache: bool = True,
    ) -> List[str]:
        if not texts:
            return []
        if not (use_cache and self.cacheable and bool(self.config.get("use_cache", True))):
            return self._translate_uncached(
                texts, source_lang=source_lang, target_lang=target_lang, dialect=dialect, glossary=glossary
            )

        target_key = f"{target_lang}:{dialect or ''}"
        g_sig = _glossary_signature(glossary)
        model_id = self.model_identifier()
        cache = _CueTranslationCache(self.config.get("cache_db"))
        try:
            keys = [cache.make_key(self.name, model_id, target_key, g_sig, t) for t in texts]
            hits = cache.get_many(keys)
            miss_indices = [i for i, k in enumerate(keys) if k not in hits]
            if miss_indices:
                miss_texts = [texts[i] for i in miss_indices]
                translated_misses = self._translate_uncached(
                    miss_texts, source_lang=source_lang, target_lang=target_lang, dialect=dialect, glossary=glossary
                )
                new_rows: List[Tuple[str, str]] = []
                for idx, tr in zip(miss_indices, translated_misses):
                    k = keys[idx]
                    hits[k] = tr
                    new_rows.append((k, tr))
                cache.put_many(new_rows)
            return [hits[k] for k in keys]
        finally:
            cache.close()

    def cleanup(self) -> None:
        pass


class MockTranslator(BaseTranslator):
    """Deterministic offline translator for CI and pipeline tests."""

    name = "mock"
    cacheable = False

    def _translate_uncached(
        self,
        texts: List[str],
        *,
        source_lang: str = "auto",
        target_lang: str = "zh",
        dialect: Optional[str] = None,
        glossary: Optional[Dict[str, str]] = None,
    ) -> List[str]:
        tag = dialect or target_lang
        out: List[str] = []
        for t in texts:
            s = t.strip()
            if not s or s == "< No Speech >":
                out.append(s)
                continue
            if glossary:
                for k, v in glossary.items():
                    s = s.replace(k, v)
            out.append(f"[{tag}] {s}")
        return out


class LocalDictTranslator(BaseTranslator):
    """Lightweight rule/phrase fallback translator when no LLM/API is configured."""

    name = "local"
    cacheable = False
    PHRASES = {
        "hello": "你好",
        "thank you": "谢谢",
        "welcome": "欢迎",
        "goodbye": "再见",
    }

    def _translate_uncached(
        self,
        texts: List[str],
        *,
        source_lang: str = "auto",
        target_lang: str = "zh",
        dialect: Optional[str] = None,
        glossary: Optional[Dict[str, str]] = None,
    ) -> List[str]:
        out: List[str] = []
        for t in texts:
            res = t.strip()
            if glossary:
                for k, v in glossary.items():
                    res = res.replace(k, v)
            for src, dst in self.PHRASES.items():
                res = re.sub(rf"\b{re.escape(src)}\b", dst, res, flags=re.IGNORECASE)
            out.append(res)
        return out


class OpenAICompatTranslator(BaseTranslator):
    """Concurrent OpenAI / DeepSeek / Ollama / OpenAI-compatible subtitle translator."""

    name = "openai"

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(config)
        from openai import OpenAI

        base_url = self.config.get("base_url") or os.environ.get("OPENAI_BASE_URL")
        api_key = self.config.get("api_key") or os.environ.get("OPENAI_API_KEY") or ("ollama" if base_url else "")
        if not api_key:
            raise RuntimeError("OPENAI_API_KEY is required for openai translator backend")
        self.model = self.config.get("model") or os.environ.get("CLIPPERX_TRANSLATE_MODEL") or "gpt-4o-mini"
        self.client = OpenAI(api_key=api_key, base_url=base_url)

    def model_identifier(self) -> str:
        return self.model

    def _translate_uncached(
        self,
        texts: List[str],
        *,
        source_lang: str = "auto",
        target_lang: str = "zh",
        dialect: Optional[str] = None,
        glossary: Optional[Dict[str, str]] = None,
    ) -> List[str]:
        target_name = resolve_target_label(target_lang, dialect)
        dialect_note = " Use natural spoken idioms of the requested regional dialect." if dialect else ""
        glossary_hint = ""
        if glossary:
            pairs = "; ".join(f"{k} -> {v}" for k, v in glossary.items())
            glossary_hint = f" Use these glossary terms consistently: {pairs}."

        chunk_size = int(self.config.get("batch_size", 20))
        max_workers = int(self.config.get("max_workers", 4))
        temp = float(self.config.get("temperature", 0.2))

        def do_chunk(batch: List[str]) -> List[str]:
            numbered = "\n".join(f"{idx + 1}. {' '.join(t.split())}" for idx, t in enumerate(batch))
            prompt = (
                f"Translate each numbered subtitle line into natural, concise {target_name} suitable for video captions."
                f"{dialect_note}{glossary_hint} "
                f"Return ONLY the translated lines in the exact same 'N. text' format.\n\n{numbered}"
            )
            resp = self.client.chat.completions.create(
                model=self.model,
                messages=[{"role": "user", "content": prompt}],
                temperature=temp,
            )
            content = (resp.choices[0].message.content or "").strip()
            parsed = _parse_numbered_lines(content)
            return [parsed.get(idx + 1, orig) for idx, orig in enumerate(batch)]

        return _run_chunked_translation(texts, chunk_size, do_chunk, max_workers=max_workers)


class HunyuanMTTranslator(BaseTranslator):
    """Batched local HY-MT1.5 / Hunyuan-MT translator compatible with transformers 4.57.x."""

    name = "hunyuan"
    DEFAULT_MODEL = "tencent/HY-MT1.5-1.8B"

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(config)
        import contextlib
        import sys
        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer

        self.model_id = (
            self.config.get("model")
            or os.environ.get("CLIPPERX_HUNYUAN_MODEL")
            or self.DEFAULT_MODEL
        )
        quant = str(self.config.get("quant", "auto")).lower()
        load_kwargs: Dict[str, Any] = {"low_cpu_mem_usage": True}

        if torch.cuda.is_available():
            total_gb = torch.cuda.get_device_properties(0).total_memory / (1024 ** 3)
            want_4bit = quant == "4bit" or (quant == "auto" and ("7b" in self.model_id.lower() or total_gb < 8.0))
            if want_4bit:
                try:
                    from transformers import BitsAndBytesConfig
                    load_kwargs["quantization_config"] = BitsAndBytesConfig(load_in_4bit=True)
                    load_kwargs["device_map"] = "auto"
                except Exception:
                    load_kwargs["torch_dtype"] = torch.bfloat16
            else:
                load_kwargs["torch_dtype"] = torch.bfloat16

        with contextlib.redirect_stdout(sys.stderr):
            self.tokenizer = AutoTokenizer.from_pretrained(self.model_id)
            if self.tokenizer.pad_token is None and self.tokenizer.eos_token is not None:
                self.tokenizer.pad_token = self.tokenizer.eos_token
            self.tokenizer.padding_side = "left"
            self.model = AutoModelForCausalLM.from_pretrained(self.model_id, **load_kwargs)
            if "device_map" not in load_kwargs and torch.cuda.is_available():
                self.model = self.model.to("cuda")
            self.model.eval()

    def model_identifier(self) -> str:
        return self.model_id

    @staticmethod
    def _clean_output(decoded: str, fallback: str) -> str:
        m = re.search(r"<\|extra_0\|>(.*?)<\|eos\|>", decoded, re.DOTALL)
        if m:
            decoded = m.group(1).strip()
        cleaned = re.sub(r"^(翻译|译文|中文|Translation)\s*[:：]\s*", "", decoded).strip()
        return cleaned or fallback

    def _build_prompt_ids(self, prompt: str) -> List[int]:
        messages = [{"role": "user", "content": prompt}]
        try:
            ids = self.tokenizer.apply_chat_template(
                messages,
                tokenize=True,
                add_generation_prompt=True,
            )
        except TypeError:
            ids = self.tokenizer.apply_chat_template(messages, tokenize=True)
        return list(ids[0] if ids and isinstance(ids[0], list) else ids)

    def _generate_batch_prompts(self, prompts: List[str], max_new_tokens: int) -> List[str]:
        import torch

        encoded = [self._build_prompt_ids(p) for p in prompts]
        max_len = max(len(x) for x in encoded)
        pad_id = self.tokenizer.pad_token_id if self.tokenizer.pad_token_id is not None else 0
        padded_ids = [[pad_id] * (max_len - len(x)) + x for x in encoded]
        attn_masks = [[0] * (max_len - len(x)) + [1] * len(x) for x in encoded]

        input_tensor = torch.tensor(padded_ids, dtype=torch.long, device=self.model.device)
        mask_tensor = torch.tensor(attn_masks, dtype=torch.long, device=self.model.device)
        with torch.no_grad():
            outputs = self.model.generate(
                input_ids=input_tensor,
                attention_mask=mask_tensor,
                max_new_tokens=max_new_tokens,
                do_sample=False,
                use_cache=True,
                repetition_penalty=1.05,
                pad_token_id=pad_id,
            )
        out_texts: List[str] = []
        for i in range(len(prompts)):
            gen = outputs[i][max_len:]
            out_texts.append(self.tokenizer.decode(gen, skip_special_tokens=True).strip())
        return out_texts

    def _translate_uncached(
        self,
        texts: List[str],
        *,
        source_lang: str = "auto",
        target_lang: str = "zh",
        dialect: Optional[str] = None,
        glossary: Optional[Dict[str, str]] = None,
    ) -> List[str]:
        target_name = resolve_target_label(target_lang, dialect)
        g_note = (" Terminology: " + ", ".join(f"{k}={v}" for k, v in glossary.items()) + ".") if glossary else ""
        chunk_size = int(self.config.get("batch_size", 8))

        def do_chunk(batch: List[str]) -> List[str]:
            if len(batch) > 1:
                numbered = "\n".join(f"[{i + 1}] {' '.join(t.split())}" for i, t in enumerate(batch))
                batch_prompt = (
                    f"Translate each numbered line below into natural, concise {target_name} subtitle lines.{g_note} "
                    f"Keep the exact '[N] translated' format with no extra explanations.\n\n{numbered}"
                )
                est_tokens = max(128, min(1536, sum(len(t) for t in batch) * 3))
                raw = self._generate_batch_prompts([batch_prompt], est_tokens)[0]
                parsed = _parse_numbered_lines(raw)
                if len(parsed) == len(batch):
                    return [self._clean_output(parsed[i + 1], batch[i]) for i in range(len(batch))]

            prompts = [
                f"Translate the following segment into {target_name}, without additional explanation.{g_note}\n\n{' '.join(t.split())}"
                for t in batch
            ]
            est_tokens = max(64, min(512, max((len(t) for t in batch), default=20) * 3))
            decoded_list = self._generate_batch_prompts(prompts, est_tokens)
            return [self._clean_output(dec, orig) for dec, orig in zip(decoded_list, batch)]

        return _run_chunked_translation(texts, chunk_size, do_chunk, max_workers=1)

    def cleanup(self) -> None:
        if hasattr(self, "model"):
            del self.model
        if hasattr(self, "tokenizer"):
            del self.tokenizer
        gc.collect()
        try:
            import torch
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:
            pass


class HyMT3GGUFTranslator(BaseTranslator):
    """Single-env conflict-free GGUF/Ollama translator for tencent/Hy-MT3-1.8B-GGUF."""

    name = "hymt3"
    DEFAULT_REPO = "tencent/Hy-MT3-1.8B-GGUF"

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(config)
        self._llm = None
        self._http_delegate: Optional[OpenAICompatTranslator] = None
        self.quant = str(self.config.get("quant", "Q8_0")).upper()
        if self.quant in ("AUTO", "BF16", "4BIT"):
            self.quant = "Q4_K_M" if self.quant == "4BIT" else "Q8_0"
        self.model_spec = str(self.config.get("model") or self.DEFAULT_REPO)

        endpoint = self.config.get("base_url") or os.environ.get("CLIPPERX_HYMT3_ENDPOINT")
        if endpoint:
            self._http_delegate = OpenAICompatTranslator({
                **self.config,
                "base_url": endpoint,
                "model": self.config.get("model") or "hy-mt3-1.8b",
                "temperature": 0.7,
            })
            return

        try:
            from llama_cpp import Llama  # type: ignore

            gguf_path = self._resolve_gguf_file(self.model_spec, self.quant)
            self._llm = Llama(model_path=str(gguf_path), n_ctx=8192, n_gpu_layers=-1, verbose=False)
            self._resolved_model = str(gguf_path.name)
            return
        except ImportError:
            pass

        ollama_url = self._probe_ollama_endpoint()
        if ollama_url:
            model_tag = self.config.get("model") or self._pick_ollama_model(ollama_url)
            self._http_delegate = OpenAICompatTranslator({
                **self.config,
                "base_url": f"{ollama_url}/v1",
                "api_key": "ollama",
                "model": model_tag,
                "temperature": 0.7,
            })
            self._resolved_model = model_tag
            return

        raise RuntimeError(
            "Hy-MT3 GGUF backend requires either `llama-cpp-python` in this environment or a local "
            "Ollama / llama-server instance (e.g. CLIPPERX_HYMT3_ENDPOINT=http://127.0.0.1:11434/v1). "
            "Alternatively, run `--backend hunyuan` (defaults to native transformers HY-MT1.5-1.8B)."
        )

    @staticmethod
    def _resolve_gguf_file(model_spec: str, quant: str) -> Path:
        p = Path(model_spec)
        if p.is_file():
            return p
        from huggingface_hub import hf_hub_download, list_repo_files

        filename = f"Hy-MT3-1.8B-{quant}.gguf"
        try:
            files = list_repo_files(model_spec)
            q_low = quant.lower()
            matches = [f for f in files if f.lower().endswith(".gguf") and q_low in f.lower()]
            if not matches:
                matches = [f for f in files if f.lower().endswith(".gguf")]
            if matches:
                filename = matches[0]
        except Exception:
            pass
        local_p = hf_hub_download(repo_id=model_spec, filename=filename)
        return Path(local_p)

    @staticmethod
    def _probe_ollama_endpoint() -> Optional[str]:
        import urllib.request
        base = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
        if not base.startswith("http"):
            base = f"http://{base}"
        try:
            with urllib.request.urlopen(f"{base}/api/tags", timeout=1.5) as resp:
                if resp.status == 200:
                    return base
        except Exception:
            return None
        return None

    @staticmethod
    def _pick_ollama_model(base_url: str) -> str:
        import urllib.request
        try:
            with urllib.request.urlopen(f"{base_url}/api/tags", timeout=2.0) as resp:
                models = [m.get("name", "") for m in json.loads(resp.read().decode("utf-8")).get("models", [])]
            for m in models:
                if "hy-mt" in m.lower() or "hymt" in m.lower():
                    return m
            if models:
                return models[0]
        except Exception:
            pass
        return "hy-mt3-1.8b"

    def model_identifier(self) -> str:
        return getattr(self, "_resolved_model", self.model_spec)

    def _translate_uncached(
        self,
        texts: List[str],
        *,
        source_lang: str = "auto",
        target_lang: str = "zh",
        dialect: Optional[str] = None,
        glossary: Optional[Dict[str, str]] = None,
    ) -> List[str]:
        if self._http_delegate is not None:
            return self._http_delegate._translate_uncached(
                texts, source_lang=source_lang, target_lang=target_lang, dialect=dialect, glossary=glossary
            )

        assert self._llm is not None
        target_name = resolve_target_label(target_lang, dialect)
        g_note = (" Terminology: " + ", ".join(f"{k}={v}" for k, v in glossary.items()) + ".") if glossary else ""
        chunk_size = int(self.config.get("batch_size", 8))

        def ask_llm(prompt: str, max_tok: int) -> str:
            res = self._llm.create_chat_completion(
                messages=[{"role": "user", "content": prompt}],
                temperature=0.7,
                top_p=0.6,
                top_k=20,
                repeat_penalty=1.05,
                max_tokens=max_tok,
            )
            return str(res["choices"][0]["message"]["content"] or "").strip()

        def do_chunk(batch: List[str]) -> List[str]:
            if len(batch) > 1:
                numbered = "\n".join(f"[{i + 1}] {' '.join(t.split())}" for i, t in enumerate(batch))
                p = (
                    f"Translate each numbered line into {target_name}, keeping the '[N] translated' format, "
                    f"without additional explanation.{g_note}\n\n{numbered}"
                )
                parsed = _parse_numbered_lines(ask_llm(p, max(128, min(2048, len(numbered) * 2))))
                if len(parsed) == len(batch):
                    return [parsed[i + 1] or batch[i] for i in range(len(batch))]

            out: List[str] = []
            for t in batch:
                p = f"Translate the following segment into {target_name}, without additional explanation.{g_note}\n\n{t.strip()}"
                out.append(ask_llm(p, max(64, min(512, len(t) * 3))) or t)
            return out

        return _run_chunked_translation(texts, chunk_size, do_chunk, max_workers=1)

    def cleanup(self) -> None:
        if self._llm is not None:
            del self._llm
            self._llm = None
        gc.collect()


class ApplyTranslationsBackend(BaseTranslator):
    """Apply pre-translated lines supplied by caller or host coding agent via JSON."""

    name = "apply"
    cacheable = False

    def _translate_uncached(
        self,
        texts: List[str],
        *,
        source_lang: str = "auto",
        target_lang: str = "zh",
        dialect: Optional[str] = None,
        glossary: Optional[Dict[str, str]] = None,
    ) -> List[str]:
        raw = self.config.get("translations")
        if isinstance(raw, list):
            if len(raw) != len(texts):
                raise ValueError(f"Expected {len(texts)} translations in JSON list, got {len(raw)}")
            return [str(x).strip() for x in raw]
        if isinstance(raw, dict):
            return [str(raw.get(str(i + 1), raw.get(i + 1, orig))).strip() for i, orig in enumerate(texts)]
        raise ValueError("translations_json must be a JSON array or {index: text} mapping")


class DeepLTranslator(BaseTranslator):
    name = "deepl"

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(config)
        self.api_key = self.config.get("api_key") or os.environ.get("DEEPL_API_KEY")
        if not self.api_key:
            raise RuntimeError("DEEPL_API_KEY is required for deepl translator backend")
        self.base_url = "https://api-free.deepl.com/v2/translate"

    def _translate_uncached(
        self,
        texts: List[str],
        *,
        source_lang: str = "auto",
        target_lang: str = "zh",
        dialect: Optional[str] = None,
        glossary: Optional[Dict[str, str]] = None,
    ) -> List[str]:
        import requests

        tgt = "ZH" if target_lang.lower().startswith("zh") else target_lang.upper()
        headers = {"Authorization": f"DeepL-Auth-Key {self.api_key}"}
        resp = requests.post(self.base_url, headers=headers, data={"text": texts, "target_lang": tgt}, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        return [item["text"] for item in data.get("translations", [])] or texts


class GoogleTranslator(BaseTranslator):
    name = "google"

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(config)
        self.api_key = self.config.get("api_key") or os.environ.get("GOOGLE_TRANSLATE_API_KEY")
        if not self.api_key:
            raise RuntimeError("GOOGLE_TRANSLATE_API_KEY is required for google translator backend")
        self.base_url = "https://translation.googleapis.com/language/translate/v2"

    def _translate_uncached(
        self,
        texts: List[str],
        *,
        source_lang: str = "auto",
        target_lang: str = "zh",
        dialect: Optional[str] = None,
        glossary: Optional[Dict[str, str]] = None,
    ) -> List[str]:
        import requests

        tgt = "zh-CN" if target_lang == "zh" else target_lang
        resp = requests.post(self.base_url, params={"key": self.api_key}, json={"q": texts, "target": tgt, "format": "text"}, timeout=30)
        resp.raise_for_status()
        items = resp.json().get("data", {}).get("translations", [])
        return [it.get("translatedText", orig) for it, orig in zip(items, texts)] if items else texts


def build_translator(backend: str, config: Optional[Dict[str, Any]] = None) -> BaseTranslator:
    b = backend.lower()
    mapping: Dict[str, Any] = {
        "hymt3": HyMT3GGUFTranslator,
        "gguf": HyMT3GGUFTranslator,
        "ollama": HyMT3GGUFTranslator,
        "hunyuan": HunyuanMTTranslator,
        "hunyuanmt": HunyuanMTTranslator,
        "openai": OpenAICompatTranslator,
        "deepl": DeepLTranslator,
        "google": GoogleTranslator,
        "apply": ApplyTranslationsBackend,
        "local": LocalDictTranslator,
        "mock": MockTranslator,
    }
    if b not in mapping:
        raise ValueError(f"Unknown translation backend '{backend}'. Choices: {', '.join(mapping)}")
    cfg = dict(config or {})
    if b == "ollama" and not cfg.get("base_url"):
        cfg["base_url"] = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/") + "/v1"
    return mapping[b](cfg)
