"""Bounded presentation events; does not change native scheduling decisions."""
import dataclasses
import json
from pathlib import Path


def observe_worker(message,queue):
    if not isinstance(message,dict) or message.get('method') not in {'item/started','item/completed'}:return
    params=message.get('params') or {}
    if not isinstance(params,dict):return
    item=params.get('item') or {}
    if not isinstance(item,dict) or item.get('type') not in {'commandExecution','fileChange','mcpToolCall'}:return
    kind=item['type'];finished=message['method']=='item/completed'
    label={'commandExecution':'执行命令','fileChange':'修改文件','mcpToolCall':'调用工具'}[kind]
    detail=str(item.get('command') or item.get('tool') or '')[:160]
    # Completion of a tool is not completion of the entire task.
    failed=item.get('status') in {'failed','declined'} or (item.get('exitCode') is not None and item['exitCode']!=0)
    state=('失败' if failed else '结束') if finished else '开始'
    event={'kind':'execution_progress','event_id':str(item.get('id') or '')+':'+message['method'],
        'thread_id':params.get('threadId'),'item_id':item.get('id'),'state':state,
        'message':f'{label}{state}'+('：'+detail if detail else '')}
    offer(queue,event)


def offer(queue,event):
    if queue.full():queue.get_nowait()
    queue.put_nowait(event)


def record_plan(directory,queue,context,plan):
    record={'request_id':context.request_id,'owner_id':context.owner_id,
            'turn_id':context.turn.turn_id if context.turn else None,'plan':dataclasses.asdict(plan)}
    with (Path(directory)/'coordinator-plans.jsonl').open('a',encoding='utf-8') as out:
        out.write(json.dumps(record,ensure_ascii=False)+'\n')
    names={'CreateTaskCommand':'委派任务','SendTaskCommand':'追加指令','UpdateContractCommand':'调整任务约定',
           'CancelTaskCommand':'取消任务','ResolveInteractionCommand':'处理确认'}
    steps=[names.get(type(command).__name__,'调度动作')+'：'+str(
        getattr(command,'instruction',None) or getattr(command,'objective',None) or
        getattr(command,'task_id',None) or getattr(command,'interaction_id',''))[:400] for command in plan.commands]
    if not steps and not plan.question:return
    offer(queue,{'kind':'coordinator_plan','event_id':context.request_id,'turn_id':record['turn_id'],
        'summary':plan.speech[:500],'steps':steps[:12],
        'question':getattr(plan.question,'prompt','') if plan.question else '',
        'message':'Coordinator 协调方案（待 Runtime 校验）'})
