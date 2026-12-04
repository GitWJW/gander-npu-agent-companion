"""Use ASR as a cheap second check before a native task_start is dispatched."""
import re

# This is a conservative dispatch confirmation, not a replacement chat router.
# Native Gander still selects all tools. A recognized ordinary chat turn or a
# garbled task without a clear action/object should ask rather than start work.
_EXTERNAL = re.compile(
    r'工作区|工作目录|当前目录|文件|文档|报告|表格|附件|资料|代码|程序|脚本|'
    r'查询|检索|搜索|查找|查一下|查一查|查资料|读取|保存|生成|创建|新建|编写|修改|'
    r'整理|总结|汇总|优化|统计|下载|上传|计算机|会议记录|任务|数据|暗号|要点|'
    r'部署|构建|安装|测试|核对|导出|提取|计划书|撰写|运行|执行|'
    r'\b(?:workspace|file|document|directory|report|code|script|lookup|search|'
    r'create|read|list|write|save|edit|summari[sz]e|download|upload|test|build|run|task)\b', re.I)


def has_external_task_evidence(text):
    return bool(_EXTERNAL.search(str(text or '')))


_CHAT = re.compile(r'随便讲|随便说|讲个故事|讲点内容|介绍一下你自己|你是谁|你叫什么|'
                   r'一加一|中国的?(?:古代史|近代史|四大发明)|你好|hello|tell me a story', re.I)
_WORKSPACE_LABEL = re.compile(r'工作区|文件|文档|报告|附件|目录|代码|表格|程序|workspace|file|document|directory|report|code|script', re.I)


def needs_task_clarification(text, task_name):
    """Only reject clear chat or a workspace-task proposal without matching evidence.

    Other native task types are not constrained to a list of supported verbs.
    """
    if has_external_task_evidence(text):
        return False
    return bool(_CHAT.search(str(text or '')) or _WORKSPACE_LABEL.search(str(task_name or '')))


def incomplete_task_followup(text):
    """Do not send a dangling noun phrase as a standalone Worker update.

    A short answer to a pending clarification is valid; the caller checks
    that interaction separately. Keep complete directives such as "用红色的".
    """
    phrase = str(text or '').strip().rstrip('。！？.!?，,、 ')
    if not phrase or re.fullmatch(r'(?:嗯|呃|额|啊|哦|这个|那个|这份|那份|这个的|那个的)+', phrase):
        return True
    if _CHAT.search(phrase) and not has_external_task_evidence(phrase):
        return True
    if len(phrase) <= 18 and phrase.endswith(('的', '这个', '那个', '这份', '那份')):
        return not re.search(r'^(?:请|帮我|给我|用|改|换|添加|增加|删除|去掉|保留|只要|不要|选|按|把|将|继续|再|读取|看|打开|做|写|生成|总结|整理|查询|读|说|讲|介绍)', phrase)
    return False


def explicit_clarification_reply(text):
    """Only a deliberately addressed voice reply is automatically submitted."""
    if str(text or '').strip().endswith(('？','?','吗')):
        return None
    match = re.match(r'^\s*(?:任务确认|确认术语|任务补充|补充任务信息|回答(?:刚才|当前|这个)?的?任务|'
                     r'刚才的(?:任务|报告)主题(?:是|为)|我(?:说|指)的是|准确名称是|英文名称是|英文是)'
                     r'\s*[：:，,、\s]*\s*(.+?)\s*$', str(text or ''))
    if not match:
        return None
    answer = match.group(1).strip().rstrip('。！？')
    return answer if len(answer) >= 2 and not incomplete_task_followup(answer) else None


def existing_task_continuation(text):
    phrase = str(text or '').strip()
    if re.search(r'另(?:一|一个)|新(?:建|的|一)个|另外|换一个', phrase):
        return False
    return bool(re.search(r'(?:继续|接着|完成|恢复).{0,12}(?:这个|刚才|原来|原有|之前|该|这份|上述).{0,15}(?:任务|报告|文档|工作)', phrase)
                or re.fullmatch(r'[\s，]*(?:请|帮我|我)?(?:继续|接着|恢复)(?:执行|完成|写)?[。！？.!?]*', phrase))


def clarification_candidate(text):
    """An unaddressed nearby utterance is a suggestion, never consent."""
    text = str(text or '').strip()
    if not text or len(text)>160 or existing_task_continuation(text) or text.endswith(('？','?')):
        return False
    if _CHAT.search(text) and not has_external_task_evidence(text):
        return False
    if re.match(r'^(?:请|帮我|给我|麻烦).{0,8}(?:编写|创建|新建|读取|查询|搜索|生成|写|讲|介绍)', text):
        return False
    return not re.fullmatch(r'[嗯呃啊哦好是的，。！？\s]+', text)


def report_subject_conflict(text, name):
    """Compare two independent report-topic hypotheses, never guess a term."""
    source = re.search(r'关于\s*(.{1,60}?)\s*的?\s*(?:技术)?调研报告', str(text or ''))
    label = re.search(r'^(?:撰写|编写|生成|创建|完成|写)?\s*(.{1,60}?)\s*(?:技术)?调研报告', str(name or ''))
    if not source or not label:
        return False
    def norm(value):
        return ''.join(c for c in value.casefold() if c.isalnum()).strip('的')
    a,b=norm(source.group(1)),norm(label.group(1))
    return bool(a and b and a not in b and b not in a)


def generic_term_answer(text, question):
    if not any(marker in question for marker in ('名称','术语','缩写','英文','name','term','acronym')):
        return False
    return bool(re.fullmatch(r'(?:软件|程序|计算机|应用|开发|技术|工程|工具|框架|语言|模型|领域|方面|的|是|关于|这个|那个|嗯|呃|[\s，。！？])+', str(text or '').strip()))

# Only clearly addressed status questions bypass model task creation. Ordinary
# requests to create, edit, read, or continue a task still use native tools.
_TASK_STATUS_QUESTION = re.compile(
    r'(?:任务|报告|文档|代码|程序|调研|工作).{0,24}'
    r'(?:进度(?:如何|怎么样|到哪|多少)|(?:编写|撰写|写|做好|处理|执行|完成)(?:好|完|了)?(?:吗|没有|没|了没)|怎么样了|完成情况|状态如何|还在(?:执行|处理))'
    r'|(?:现在|目前|还有).{0,14}(?:进行中|正在执行|正在处理|正在进行).{0,8}任务'
    r'|(?:任务|报告|文档).{0,12}(?:好了没|好了吗|完成了吗|完成了没有)', re.I)


def task_status_question(text):
    phrase=str(text or '').strip()
    if not phrase or len(phrase)>100:return False
    if not (phrase.endswith(('？','?','吗','没有','没','了')) or '进度' in phrase or '完成情况' in phrase):
        return False
    if re.search(r'(?:帮我|请|给我|麻烦).{0,5}(?:编写|创建|读取|修改|总结|生成|保存)',phrase):
        return False
    return bool(_TASK_STATUS_QUESTION.search(phrase))
