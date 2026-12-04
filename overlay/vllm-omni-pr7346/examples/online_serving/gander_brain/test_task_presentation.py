from types import SimpleNamespace
import unittest

from task_presentation import task_timing, speech_text, spoken_delivery, permission_speech


class TaskPresentationTests(unittest.TestCase):
    def test_run_clock_ignores_browser_and_delayed_delivery(self):
        run=SimpleNamespace(task_id='t', generation=1, run_id='r', started_at_ms=10000, ended_at_ms=24734)
        task=SimpleNamespace(task_id='t',generation=1,status='completed',active_run_id='r',
                             created_at_ms=9999,updated_at_ms=25000)
        for now in (25000,104000,200000):
            timing=task_timing(task,[run],now_ms=now)
            self.assertEqual(timing['elapsed_ms'],14734)
            self.assertFalse(timing['clock_running'])

    def test_running_generation_uses_own_run(self):
        old=SimpleNamespace(task_id='t',generation=1,run_id='old',started_at_ms=1000,ended_at_ms=10000)
        new=SimpleNamespace(task_id='t',generation=2,run_id='new',started_at_ms=50000,ended_at_ms=None)
        task=SimpleNamespace(task_id='t',generation=2,status='running',active_run_id='new',created_at_ms=1000)
        self.assertEqual(task_timing(task,[old,new],now_ms=54000)['elapsed_ms'],4000)
        self.assertTrue(task_timing(task,[old,new],now_ms=54000)['clock_running'])
        self.assertEqual(task_timing(task,[old],now_ms=54000)['elapsed_ms'],0)

    def test_permission_keeps_original_and_speech_has_no_shell(self):
        original='Codex 请求执行一条命令：/bin/bash -lc "python - <<PY ..."。原因：是否允许我只读解包当前工作区的 Word 文档，提取正文用于总结？。是否允许？'
        payload={'topic':'interaction','interaction':{'kind':'permission'},'content':original,'task_name':'文档总结'}
        spoken=spoken_delivery(payload)
        self.assertEqual(payload['content'],original)
        self.assertEqual(spoken['interaction'],payload['interaction'])
        self.assertIn('提取正文用于总结',spoken['content'])
        self.assertIn('请确认是否允许',spoken['content'])
        self.assertNotIn('/bin/bash',spoken['content'])
        self.assertNotIn('python -',spoken['content'])
        self.assertNotIn('<<',speech_text('/bin/bash -lc "python - <<PY"'))
        self.assertIn('执行一条命令',permission_speech('Codex 请求执行一条命令：任意命令。是否允许？'))

    def test_markdown_result_preserves_facts_in_spoken_sentences(self):
        raw='当前工作区包含 **1 个文件**，没有子目录。\n\n| 文件名 | 类型 | 大小 |\n|---|---|---:|\n| [示例技术调研报告.md](示例技术调研报告.md) | Markdown 文档 | 4.51 KB（4,616 字节） |'
        task=SimpleNamespace(result=raw,error='',objective='查询工作区文件')
        payload={'topic':'final','status':'completed','content':raw,'task_name':'文件查询'}
        spoken=spoken_delivery(payload,task,'delivery-1')
        self.assertEqual(payload['content'],raw)
        self.assertEqual(spoken['status'],'completed')
        for marker in ('1 个文件','示例技术调研报告','Markdown 文档','4.51千字节','4616 字节'):
            self.assertIn(marker,spoken['content'])
        for marker in ('**','|','[',']','---','.md'):
            self.assertNotIn(marker,spoken['content'])
        self.assertEqual(spoken['content'].count('Markdown 文档'),1)

    def test_code_fences_and_length(self):
        value=speech_text('代码已准备。\n```python\nprint("raw code")\n```\n另有说明。')
        self.assertNotIn('print',value)
        self.assertIn('具体代码请查看任务记录',value)
        self.assertIn('另有说明',value)
        self.assertLess(len(speech_text('详细说明。'*300,120)),150)


if __name__=='__main__':
    unittest.main()
