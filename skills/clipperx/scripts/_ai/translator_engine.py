"""Unified subtitle translation engine (HunyuanMT, OpenAI-compat, DeepL, Google, local, mock)."""
from __future__ import annotations

import gc
import os
import re
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional


LANG_NAMES = {
    "zh": "Simplified Chinese",
    "en": "English",
    "ja": "Japanese",
    "ko": "Korean",
    "fr": "French",
    "de": "German",
    "es": "Spanish",
}


class BaseTranslator(ABC):
    name: str = "base"

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        self.config = config or {}

    @abstractmethod
    def translate_batch(
        self,
        texts: List[str],
        *,
        source_lang: str = "auto",
        target_lang: str = "zh",
        glossary: Optional[Dict[str, str]] = None,
    ) -> List[str]:
        ...

    def cleanup(self) -> None:
        pass


class MockTranslator(BaseTranslator):
    """Deterministic offline translator for CI and pipeline tests."""

    name = "mock"

    def translate_batch(
        self,
        texts: List[str],
        *,
        source_lang: str = "auto",
        target_lang: str = "zh",
        glossary: Optional[Dict[str, str]] = None,
    ) -> List[str]:
        out: List[str] = []
        for t in texts:
            s = t.strip()
            if not s or s == "< No Speech >":
                out.append(s)
                continue
            if glossary:
                for k, v in glossary.items():
                    s = s.replace(k, v)
            out.append(f"[{target_lang}] {s}")
        return out


class LocalDictTranslator(BaseTranslator):
    """Lightweight rule/phrase fallback translator when no LLM/API is configured."""

    name = "local"
    PHRASES = {
        "hello": "你好",
        "thank you": "谢谢",
        "welcome": "欢迎",
        "goodbye": "再见",
    }

    def translate_batch(
        self,
        texts: List[str],
        *,
        source_lang: str = "auto",
        target_lang: str = "zh",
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
    """OpenAI / DeepSeek / Qwen / any OpenAI-compatible chat completions translator."""

    name = "openai"

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(config)
        from openai import OpenAI

        api_key = self.config.get("api_key") or os.environ.get("OPENAI_API_KEY")
        base_url = self.config.get("base_url") or os.environ.get("OPENAI_BASE_URL")
        if not api_key:
            raise RuntimeError("OPENAI_API_KEY is required for openai translator backend")
        self.model = self.config.get("model") or os.environ.get("CLIPPERX_TRANSLATE_MODEL") or "gpt-4o-mini"
        self.client = OpenAI(api_key=api_key, base_url=base_url)

    def translate_batch(
        self,
        texts: List[str],
        *,
        source_lang: str = "auto",
        target_lang: str = "zh",
        glossary: Optional[Dict[str, str]] = None,
    ) -> List[str]:
        target_name = LANG_NAMES.get(target_lang, target_lang)
        glossary_hint = ""
        if glossary:
            pairs = "; ".join(f"{k} -> {v}" for k, v in glossary.items())
            glossary_hint = f" Use these glossary terms consistently: {pairs}."

        out: List[str] = []
        chunk_size = int(self.config.get("batch_size", 10))
        for i in range(0, len(texts), chunk_size):
            batch = texts[i : i + chunk_size]
            numbered = "\n".join(f"{idx + 1}. {' '.join(t.split())}" for idx, t in enumerate(batch))
            prompt = (
                f"Translate each numbered subtitle line into natural, concise {target_name} suitable for video captions.{glossary_hint} "
                f"Return ONLY the translated lines in the exact same 'N. text' format.\n\n{numbered}"
            )
            resp = self.client.chat.completions.create(
                model=self.model,
                messages=[{"role": "user", "content": prompt}],
                temperature=0.2,
            )
            content = (resp.choices[0].message.content or "").strip()
            parsed: Dict[int, str] = {}
            for line in content.splitlines():
                m = re.match(r"^\s*(\d+)\.\s*(.+)$", line)
                if m:
                    parsed[int(m.group(1))] = m.group(2).strip()
            for idx, orig in enumerate(batch):
                out.append(parsed.get(idx + 1, orig))
        return out


class HunyuanMTTranslator(BaseTranslator):
    """Local Tencent Hunyuan-MT-7B translator (unified & fixed from legacy clipperX)."""

    name = "hunyuan"

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(config)
        import contextlib
        import sys
        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer

        model_id = self.config.get("model") or os.environ.get("CLIPPERX_HUNYUAN_MODEL") or "tencent/Hunyuan-MT-7B"
        with contextlib.redirect_stdout(sys.stderr):
            self.tokenizer = AutoTokenizer.from_pretrained(model_id)
            load_kwargs: Dict[str, Any] = {"device_map": "auto", "low_cpu_mem_usage": True}
            if torch.cuda.is_available():
                load_kwargs["torch_dtype"] = torch.bfloat16
            self.model = AutoModelForCausalLM.from_pretrained(model_id, **load_kwargs)

    def _translate_one(self, text: str, target_lang: str, glossary: Optional[Dict[str, str]]) -> str:
        cleaned = " ".join(text.split()).strip()
        if len(cleaned) < 2 or cleaned == "< No Speech >":
            return cleaned
        target_name = LANG_NAMES.get(target_lang, target_lang)
        g_note = ""
        if glossary:
            g_note = "术语对照：" + "，".join(f"{k}={v}" for k, v in glossary.items()) + "。"
        prompt = f"将以下文本翻译成自然简洁的{target_name}字幕，只输出译文，不要解释。{g_note}\n\n{cleaned}"
        messages = [{"role": "user", "content": prompt}]
        inputs = self.tokenizer.apply_chat_template(
            messages,
            tokenize=True,
            add_generation_prompt=False,
            return_tensors="pt",
        )
        input_len = inputs.shape[-1]
        outputs = self.model.generate(
            inputs.to(self.model.device),
            max_new_tokens=max(64, min(512, len(cleaned) * 3)),
            do_sample=False,
            repetition_penalty=1.08,
        )
        gen_tokens = outputs[0][input_len:]
        decoded = self.tokenizer.decode(gen_tokens, skip_special_tokens=True).strip()
        # Extract <|extra_0|>...<|eos|> if chat template emitted special tokens
        m = re.search(r"<\|extra_0\|>(.*?)<\|eos\|>", decoded, re.DOTALL)
        if m:
            decoded = m.group(1).strip()
        decoded = re.sub(r"^(翻译|译文|中文)\s*[:：]\s*", "", decoded).strip()
        return decoded or cleaned

    def translate_batch(
        self,
        texts: List[str],
        *,
        source_lang: str = "auto",
        target_lang: str = "zh",
        glossary: Optional[Dict[str, str]] = None,
    ) -> List[str]:
        return [self._translate_one(t, target_lang, glossary) for t in texts]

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


class DeepLTranslator(BaseTranslator):
    name = "deepl"

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(config)
        self.api_key = self.config.get("api_key") or os.environ.get("DEEPL_API_KEY")
        if not self.api_key:
            raise RuntimeError("DEEPL_API_KEY is required for deepl translator backend")
        self.base_url = "https://api-free.deepl.com/v2/translate"

    def translate_batch(
        self,
        texts: List[str],
        *,
        source_lang: str = "auto",
        target_lang: str = "zh",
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

    def translate_batch(
        self,
        texts: List[str],
        *,
        source_lang: str = "auto",
        target_lang: str = "zh",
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
    mapping = {
        "hunyuan": HunyuanMTTranslator,
        "hunyuanmt": HunyuanMTTranslator,
        "openai": OpenAICompatTranslator,
        "deepl": DeepLTranslator,
        "google": GoogleTranslator,
        "local": LocalDictTranslator,
        "mock": MockTranslator,
    }
    if b not in mapping:
        raise ValueError(f"Unknown translation backend '{backend}'. Choices: {', '.join(mapping)}")
    return mapping[b](config)
