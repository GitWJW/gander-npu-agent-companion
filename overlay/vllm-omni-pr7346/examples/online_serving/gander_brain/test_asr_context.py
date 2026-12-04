from pathlib import Path
import tempfile
import unittest

from asr_context import WorkspaceVocabulary, is_context_echo
from task_intent import (incomplete_task_followup, explicit_clarification_reply,
                         existing_task_continuation, clarification_candidate, report_subject_conflict)
from task_intent import needs_task_clarification, task_status_question


class VocabularyTests(unittest.TestCase):
    def test_clarification_intent_does_not_guess_or_auto_submit_ambient(self):
        self.assertIsNone(explicit_clarification_reply('开发技术。'))
        self.assertEqual(explicit_clarification_reply('任务确认：Java 开发技术。'),'Java 开发技术')
        self.assertTrue(clarification_candidate('开发技术。'))
        self.assertFalse(clarification_candidate('加一等于几？'))
        self.assertIsNone(explicit_clarification_reply('英文是 Java 吗？'))
        self.assertFalse(clarification_candidate('给我讲一下中国的近代史。'))
        self.assertTrue(existing_task_continuation('我继续完成这个调研报告的内容。'))
        self.assertFalse(existing_task_continuation('帮我新建一个报告'))
        self.assertTrue(report_subject_conflict('帮我编写一份关于甲工具的技术调研报告。','撰写乙工具技术调研报告'))
        self.assertFalse(report_subject_conflict('帮我编写一份关于Java的技术调研报告。','撰写Java开发技术调研报告'))
    def test_explicit_task_status_questions(self):
        for text in ('嗯，上述的技术调研报告编写好了吗？','现在还有正在进行中的任务吗？','刚才的任务进度怎么样？','报告完成了吗？'):
            self.assertTrue(task_status_question(text),text)
        for text in ('帮我编写一个大模型技术报告。','读取一下报告内容，以简洁形式告诉我。','你准备好了吗？','给我介绍一下中国的古代史。'):
            self.assertFalse(task_status_question(text),text)

    def test_workspace_names_only_and_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/'示例项目计划书.docx').write_bytes(b'not decoded')
            (root/'示例表单验证器.py').write_text('secret file content')
            (root/'image.png').write_bytes(b'image')
            (root/'folder').mkdir()
            (root/'folder'/'private.txt').write_text('hidden')
            (root/'link.md').symlink_to(root/'示例表单验证器.py')
            context=WorkspaceVocabulary(root,ttl=0)
            first=context()
            self.assertIn('示例项目计划书',first)
            self.assertIn('示例表单验证器',first)
            self.assertNotIn('secret',first)
            self.assertNotIn('private',first)
            self.assertNotIn('link',first)
            self.assertNotIn('image',first)
            self.assertLessEqual(len(first),240)
            (root/'新的技术报告.md').write_text('new')
            self.assertIn('新的技术报告',context())

    def test_task_confirmation_keeps_native_tasks_and_rejects_mismatch(self):
        for text in ('模型，你随便讲点内容。','定制训练健身方案的会员。','给我讲一下中国的近代史。'):
            self.assertTrue(needs_task_clarification(text,'读取文档内容'))
        for text in ('帮我读取工作区的示例项目计划书','当前工作区包含哪些文件？',
                     '报告字数不要太多，保存到当前工作区','List workspace files'):
            self.assertFalse(needs_task_clarification(text,'读取文档内容'))
        self.assertFalse(needs_task_clarification('帮我订机票','预订机票'))

    def test_context_echo_is_not_a_spoken_filename(self):
        hints = 'sample utils、示例项目计划书、示例技术调研报告'
        self.assertTrue(is_context_echo('参考词汇：sample utils、示例项目计划书、示例技术调研报告。', hints))
        self.assertTrue(is_context_echo(hints, hints))
        self.assertTrue(is_context_echo('参考词汇：示例项目计划书。', hints))
        self.assertFalse(is_context_echo('示例项目计划书', hints))
        self.assertFalse(is_context_echo('帮我读取示例项目计划书', hints))
        self.assertFalse(is_context_echo('参考词汇：夏朝。', ''))

    def test_incomplete_task_followup_only_rejects_ambiguous_fragment(self):
        for text in ('建设方案的。', '这个', '呃。', '给我讲一下中国的近代史。'):
            self.assertTrue(incomplete_task_followup(text), text)
        for text in ('读取建设方案的内容', '用红色的', '第二章再加一段总结', '继续', '把报告改短一点'):
            self.assertFalse(incomplete_task_followup(text), text)
