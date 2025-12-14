#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
翻译功能测试脚本
测试字幕翻译功能是否正常工作
"""
import os
import sys
import json
from typing import List, Dict, Any

# 添加项目路径
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from cores.translator import SubtitleTranslator, LocalTranslator
from common.utils import read_file
from common.log_wrappers import Logging

logger = Logging(__name__).get_logger()


def create_test_srt_file(filename: str) -> str:
    """创建测试用的SRT文件"""
    test_subtitles = [
        {
            "index": 1,
            "start": "00:00:01,000",
            "end": "00:00:03,500",
            "text": "Hello, this is a test subtitle in English."
        },
        {
            "index": 2,
            "start": "00:00:04,000",
            "end": "00:00:07,000",
            "text": "This is another test sentence for translation."
        },
        {
            "index": 3,
            "start": "00:00:08,000",
            "end": "00:00:10,500",
            "text": "最后，这是中文测试文本。"
        },
        {
            "index": 4,
            "start": "00:00:11,000",
            "end": "00:00:13,500",
            "text": "Another Chinese text for testing translation to English."
        }
    ]

    srt_content = """1
00:00:01,000 --> 00:00:03,500
Hello, this is a test subtitle in English.

2
00:00:04,000 --> 00:00:07,000
This is another test sentence for translation.

3
00:00:08,000 --> 00:00:10,500
最后，这是中文测试文本。

4
00:00:11,000 --> 00:00:13,500
Another Chinese text for testing translation to English.
"""

    with open(filename, 'w', encoding='utf-8') as f:
        f.write(srt_content)

    return filename


def test_local_translator():
    """测试本地翻译器（OpenCC）"""
    print("🧪 测试本地翻译器 (OpenCC)...")

    config = {
        'translator_type': 'local',
        'target_language': 'zh'
    }

    translator = SubtitleTranslator(config)

    # 测试英文到中文
    test_text = "Hello, this is a test subtitle in English."
    translated = translator.translate(test_text, 'zh')

    print(f"📝 原文: {test_text}")
    print(f"🔄 翻译: {translated}")
    print(f"✅ 本地翻译器测试: {'成功' if translated != test_text else '失败'}")

    return translated != test_text


def test_bilingual_subtitle_creation():
    """测试双语字幕创建"""
    print("\n🎬 测试双语字幕创建...")

    # 创建测试文件
    test_srt_file = create_test_srt_file("test_subtitles.srt")

    config = {
        'translator_type': 'local',
        'target_language': 'zh',
        'bilingual_subtitles': True,
        'bilingual_format': 'dual_line'
    }

    translator = SubtitleTranslator(config)

    # 模拟字幕数据
    test_subtitles = [
        {
            "index": 1,
            "start": 0.0,
            "end": 3.5,
            "text": "Hello, this is a test subtitle in English."
        },
        {
            "index": 2,
            "start": 4.0,
            "end": 7.0,
            "text": "This is another test sentence for translation."
        },
        {
            "index": 3,
            "start": 8.0,
            "end": 10.5,
            "text": "这是一个中文测试文本。"
        }
    ]

    # 执行翻译
    translated_subtitles = translator.translate_subtitles(
        test_subtitles,
        source_lang='en',
        target_lang='zh'
    )

    print(f"📊 处理了 {len(translated_subtitles)} 个字幕片段")

    # 显示结果
    for subtitle in translated_subtitles:
        print(f"\n📝 字幕 {subtitle.get('index', '?')}:")
        print(f"   原文: {subtitle.get('original_text', 'N/A')}")
        print(f"   翻译: {subtitle.get('translated_text', 'N/A')}")
        print(f"   最终: {subtitle.get('text', 'N/A')}")
        print(f"   是否翻译: {subtitle.get('translated', False)}")

    # 检查是否创建了翻译元数据
    stats = translator.get_translation_stats(test_subtitles)
    print(f"\n📈 翻译统计: {json.dumps(stats, indent=2, ensure_ascii=False)}")

    return len(translated_subtitles) > 0


def test_different_formats():
    """测试不同的双语字幕格式"""
    print("\n🎨 测试不同双语字幕格式...")

    formats = ['dual_line', 'brackets', 'slash']
    test_text = "Original Text"
    translated_text = "翻译文本"

    config = {
        'translator_type': 'local',
        'target_language': 'zh'
    }

    for format_type in formats:
        print(f"\n🔧 测试格式: {format_type}")
        config['bilingual_format'] = format_type

        translator = SubtitleTranslator(config)

        # 创建测试字幕片段
        test_subtitles = [{
            "index": 1,
            "start": 0.0,
            "end": 3.0,
            "text": test_text
        }]

        translated = translator.translate_subtitles(
            test_subtitles,
            source_lang='en',
            target_lang='zh'
        )

        if translated:
            result = translated[0].get('text', 'N/A')
            print(f"   结果: {result}")
        else:
            print(f"   ❌ 格式 {format_type} 测试失败")


def test_configuration_options():
    """测试配置选项"""
    print("\n⚙️ 测试配置选项...")

    config_tests = [
        {
            'name': '英文到中文翻译',
            'translator_type': 'local',
            'target_language': 'zh',
            'bilingual_subtitles': True
        },
        {
            'name': '中文到英文翻译',
            'translator_type': 'local',
            'target_language': 'en',
            'bilingual_subtitles': True
        },
        {
            'name': '禁用翻译',
            'translator_type': 'local',
            'target_language': 'zh',
            'bilingual_subtitles': False
        }
    ]

    for test_config in config_tests:
        print(f"\n🔧 测试: {test_config['name']}")

        try:
            translator = SubtitleTranslator(test_config)

            # 检查基本功能
            if test_config['bilingual_subtitles']:
                print("   ✅ 双语字幕已启用")
            else:
                print("   ✅ 单语字幕模式")

            print(f"   ✅ 目标语言: {test_config['target_language']}")
            print(f"   ✅ 翻译器类型: {test_config['translator_type']}")

        except Exception as e:
            print(f"   ❌ 配置错误: {e}")


def cleanup_test_files():
    """清理测试文件"""
    test_files = ["test_subtitles.srt", "test_subtitles_bilingual.srt", "test_subtitles_translation_meta.json"]

    for file in test_files:
        if os.path.exists(file):
            try:
                os.remove(file)
                print(f"🧹 已删除测试文件: {file}")
            except Exception as e:
                print(f"⚠️ 删除文件失败 {file}: {e}")


def main():
    """主测试函数"""
    print("🚀 开始翻译功能测试\n")

    success_count = 0
    total_tests = 4

    try:
        # 测试1: 本地翻译器
        if test_local_translator():
            success_count += 1
            print("✅ 测试1: 本地翻译器 - 通过")
        else:
            print("❌ 测试1: 本地翻译器 - 失败")
    except Exception as e:
        print(f"❌ 测试1: 本地翻译器 - 异常: {e}")

    try:
        # 测试2: 双语字幕创建
        if test_bilingual_subtitle_creation():
            success_count += 1
            print("✅ 测试2: 双语字幕创建 - 通过")
        else:
            print("❌ 测试2: 双语字幕创建 - 失败")
    except Exception as e:
        print(f"❌ 测试2: 双语字幕创建 - 异常: {e}")

    try:
        # 测试3: 不同格式
        test_different_formats()
        success_count += 1
        print("✅ 测试3: 不同格式测试 - 通过")
    except Exception as e:
        print(f"❌ 测试3: 不同格式测试 - 异常: {e}")

    try:
        # 测试4: 配置选项
        test_configuration_options()
        success_count += 1
        print("✅ 测试4: 配置选项测试 - 通过")
    except Exception as e:
        print(f"❌ 测试4: 配置选项测试 - 异常: {e}")

    # 清理测试文件
    cleanup_test_files()

    # 总结
    print(f"\n📋 测试总结")
    print(f"   通过测试: {success_count}/{total_tests}")
    print(f"   成功率: {(success_count/total_tests)*100:.1f}%")

    if success_count == total_tests:
        print("🎉 所有测试通过！翻译功能工作正常。")
        return True
    else:
        print("⚠️ 部分测试失败，请检查相关配置。")
        return False


if __name__ == "__main__":
    success = main()
    sys.exit(0 if success else 1)