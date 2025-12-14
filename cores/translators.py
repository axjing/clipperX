import os
# os.environ["HF_HOME"] = "D:\huggingface"
import re
from transformers import AutoModelForCausalLM, AutoTokenizer

from common.log_wrappers import Logging
logger = Logging(__name__).get_logger()


class HunyuanMT:
    def __init__(self, model_name_or_path="tencent/Hunyuan-MT-7B"):
        
        self.tokenizer = AutoTokenizer.from_pretrained(model_name_or_path)
        self.model = AutoModelForCausalLM.from_pretrained(model_name_or_path, device_map="auto")
        
    def run(self, plain_text):
        # 清理文本，移除多余的空格和换行
        cleaned_text = ' '.join(plain_text.split()).strip()
        
        # 如果文本太短或者是无语音标记，直接返回
        if len(cleaned_text) < 3 or cleaned_text == "< No Speech >":
            return {"raw": plain_text, "translation": cleaned_text}
            
        # 优化提示词，更适合字幕翻译
        messages = [
            {"role": "user", "content": f"将以下英文文本翻译成简洁自然的中文，适合作为字幕使用：\n\n{cleaned_text}"},
        ]
        
        try:
            tokenized_chat = self.tokenizer.apply_chat_template(
                messages,
                tokenize=True,
                add_generation_prompt=False,
                return_tensors="pt"
            )

            outputs = self.model.generate(
                tokenized_chat.to(self.model.device), 
                max_new_tokens=min(len(cleaned_text) * 2, 256),  # 更严格的长度限制
                do_sample=True,
                temperature=0.6,  # 降低温度以获得更稳定的输出
                top_p=0.8,
                repetition_penalty=1.1
            )
            
            output_text = self.tokenizer.decode(outputs[0], skip_special_tokens=False)

            translation_text = self._split_mt_text_by_separator(output_text)
            
            # 如果提取失败，尝试直接清理输出
            if not translation_text:
                translation_text = self._clean_translation_output(output_text)
            
            # 进一步清理翻译结果
            translation_text = self._post_process_translation(translation_text, cleaned_text)
                
            result = {"raw": plain_text, "translation": translation_text}
            return result
            
        except Exception as e:
            logger.error(f"Translation error: {e}")
            return {"raw": plain_text, "translation": plain_text}  # 出错时返回原文
        
    def _split_mt_text_by_separator(self, text):
        """提取字符串中 <|extra_0|> 和 <|eos|> 之间的文本"""
        pattern = r'<\|extra_0\|>(.*?)<\|eos\|>'
        match = re.search(pattern, text, re.DOTALL)
        
        if match:
            middle_text = match.group(1).strip()
            return middle_text
        else:
            return ""

    def _clean_translation_output(self, text):
        """清理翻译输出，移除特殊标记"""
        # 移除模型特定的特殊标记
        clean_text = re.sub(r'<\|.*?\|>', '', text)
        # 移除多余的空格和换行
        clean_text = ' '.join(clean_text.split()).strip()
        return clean_text

    def _post_process_translation(self, translation, original):
        """后处理翻译结果，确保质量"""
        # 移除可能的多余内容
        translation = re.sub(r'^(翻译|译文|中文):?\s*', '', translation, flags=re.IGNORECASE)
        translation = translation.strip()
        
        # 如果翻译结果与原文相同或为空，返回原文
        if not translation or translation == original:
            return original
            
        # 限制翻译长度（不超过原文长度的1.5倍）
        max_length = len(original) * 1.5
        if len(translation) > max_length:
            translation = translation[:int(max_length)] + "..."
            
        return translation


if __name__ == "__main__":
    translator = HunyuanMT()
    result = translator.run("hello, this is a test for subtitle translation.")
    print(f"Original: {result['raw']}")
    print(f"Translation: {result['translation']}")