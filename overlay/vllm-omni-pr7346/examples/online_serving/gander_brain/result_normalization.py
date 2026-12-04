"""Conservative Worker final JSON framing repair; never invent task results."""
import copy
import json
import logging
from pathlib import Path


def valid_result(value):
    if not isinstance(value, dict): return False
    required={'status','full_result','artifacts','assumptions','unresolved','work_state'}
    if set(value)!=required: return False
    if not isinstance(value['status'],str) or value['status'] not in {'completed','partial','failed','cancelled','needs_input','awaiting_confirmation'}: return False
    if not isinstance(value['full_result'],str) or not value['full_result'].strip(): return False
    if not all(isinstance(value[k],list) for k in ('artifacts','assumptions','unresolved')): return False
    if not all(isinstance(x,str) for k in ('assumptions','unresolved') for x in value[k]): return False
    state=value['work_state']
    if not isinstance(state,dict) or set(state)!={'completed','artifacts','decisions','next_step'}: return False
    if not all(isinstance(state.get(k),list) for k in ('completed','artifacts','decisions')): return False
    if not all(isinstance(x,str) for k in ('completed','decisions') for x in state[k]): return False
    for artifact in value['artifacts']+state['artifacts']:
        if not isinstance(artifact,dict) or set(artifact)!={'name','ref','description'}: return False
        if not all(isinstance(x,str) for x in artifact.values()): return False
    return state['next_step'] is None or isinstance(state['next_step'],str)


def unique_object(pairs):
    value={}
    for key,item in pairs:
        if key in value: raise ValueError('Duplicate JSON key')
        value[key]=item
    return value


def normalize_result(text):
    if not isinstance(text,str) or len(text)>131072: return text
    raw=text.strip()
    for _ in range(3):
        try:
            value=json.loads(raw,object_pairs_hook=unique_object)
        except (ValueError,TypeError):
            start=raw.find('{')
            if start<0: return text
            try: value,end=json.JSONDecoder(object_pairs_hook=unique_object).raw_decode(raw[start:])
            except ValueError: return text
            if raw[start+end:].strip() not in {'','```'}: return text
        if isinstance(value,str):
            raw=value.strip();continue
        if isinstance(value,dict) and value.get('status')=='completed' and (
                not isinstance(value.get('full_result'),str) or not value['full_result'].strip()):
            value={**value,'status':'partial','full_result':'Worker 声称完成，但未返回实际结果内容；请核对执行证据。'}
            if isinstance(value.get('unresolved'),list):
                value['unresolved']=[*value['unresolved'],'Empty or missing full_result']
            return json.dumps(value,ensure_ascii=False)
        if not valid_result(value): return text
        # Preserve valid payloads; only framing is repaired, never the contents/status.
        try:
            if isinstance(json.loads(text,object_pairs_hook=unique_object),dict): return text
        except ValueError: pass
        return json.dumps(value,ensure_ascii=False)
    return text


class WorkerResultQueue:
    def __init__(self, original, path, is_coordinator, observer=None):
        self.original,self.path,self.is_coordinator=original,Path(path),is_coordinator
        self.observer=observer

    def __getattr__(self,name): return getattr(self.original,name)

    async def put(self,message): await self.original.put(message)
    def put_nowait(self,message): return self.original.put_nowait(message)
    def qsize(self): return self.original.qsize()
    def empty(self): return self.original.empty()
    def task_done(self): return self.original.task_done()
    async def join(self): return await self.original.join()

    async def get(self):
        raw=await self.original.get()
        if self.is_coordinator() or not isinstance(raw,dict): return raw
        if self.observer:
            try: self.observer(raw)
            except Exception: logging.getLogger('uvicorn.error').warning('Worker presentation event failed',exc_info=True)
        if raw.get('method') not in {'item/completed','turn/completed'}: return raw
        message=copy.deepcopy(raw);params=message.get('params') or {}
        if not isinstance(params,dict): return raw
        items=[]
        if message.get('method')=='item/completed': items=[params.get('item')]
        if message.get('method')=='turn/completed':
            turn=params.get('turn') or {}
            if not isinstance(turn,dict): return raw
            items=turn.get('items') or []
        if not isinstance(items,list): return raw
        changed=False
        for item in items:
            if not isinstance(item,dict) or item.get('type')!='agentMessage' or item.get('phase')=='commentary': continue
            text=item.get('text');normalized=normalize_result(text)
            if normalized!=text: item['text']=normalized;changed=True
        if changed:
            try:
                self.path.parent.mkdir(parents=True,exist_ok=True)
                with self.path.open('a',encoding='utf-8') as out:
                    out.write(json.dumps({'raw':raw,'normalized':message},ensure_ascii=False)+'\n')
            except OSError:
                logging.getLogger('uvicorn.error').error('Cannot save Worker result evidence; normalization still delivered',exc_info=True)
            logging.getLogger('uvicorn.error').info('[brain.result] worker_final_framing_normalized method=%s',message.get('method'))
        return message if changed else raw
