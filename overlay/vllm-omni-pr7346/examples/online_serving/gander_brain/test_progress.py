import asyncio,unittest,tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from progress import observe_worker,record_plan
from bridge import BrainBridge

class ProgressTests(unittest.IsolatedAsyncioTestCase):
    async def test_worker_progress_contains_no_tool_output(self):
        queue=asyncio.Queue(maxsize=2)
        raw={'method':'item/completed','params':{'threadId':'thread','item':{
            'id':'command','type':'commandExecution','command':'pwd','exitCode':0,'aggregatedOutput':'private output'}}}
        observe_worker(raw,queue);event=queue.get_nowait()
        self.assertIn('pwd',event['message']);self.assertNotIn('private output',str(event))
        self.assertEqual(event['state'],'结束')
        for _ in range(5):observe_worker(raw,queue)
        self.assertEqual(queue.qsize(),2)

    async def test_progress_voice_safe_pause_and_final_priority(self):
        bridge=object.__new__(BrainBridge)
        queue=asyncio.Queue()
        ledger=SimpleNamespace(list_runs=lambda owner:[],get_task=lambda tid:SimpleNamespace(status='running'))
        deliveries=[]
        bridge.gateway=SimpleNamespace(presentation_queue=queue,ledger=ledger,pending_deliveries=lambda owner:deliveries)
        bridge.owner='owner';bridge.progress_voice=True;bridge.progress_pending={};bridge.last_progress_voice=0
        bridge.pending={};bridge.turn_calls={'turn':'call'};bridge.task_calls={'task':'call'}
        bridge.emit=AsyncMock();bridge.append_context=AsyncMock();bridge.safe_pause=lambda:False
        queue.put_nowait({'kind':'execution_progress','event_id':'tool','thread_id':'thread',
                         'item_id':'command','message':'执行命令结束：pwd'})
        await bridge.progress_tick()
        self.assertFalse(bridge.progress_pending)
        bridge.append_context.assert_not_awaited()
        bridge.emit.reset_mock()
        event={'kind':'coordinator_plan','event_id':'plan','turn_id':'turn','steps':['Read files'],'summary':'Inspect files'}
        queue.put_nowait(event);await bridge.progress_tick()
        bridge.append_context.assert_not_awaited();bridge.emit.assert_awaited_once()
        bridge.safe_pause=lambda:True;deliveries.append('final');await bridge.progress_tick()
        bridge.append_context.assert_not_awaited()
        deliveries.clear()
        future=asyncio.get_running_loop().create_future()
        bridge.live_voice=SimpleNamespace(current=lambda:future)
        await bridge.progress_tick();bridge.append_context.assert_not_awaited()
        future.set_result('actual ASR complete')
        await bridge.progress_tick()
        self.assertEqual(bridge.append_context.await_count,1)
        self.assertEqual(bridge.append_context.call_args.kwargs['call_id'],'call')
        queue.put_nowait(event);await bridge.progress_tick()
        self.assertEqual(bridge.append_context.await_count,1)

    async def test_terminal_task_drops_stale_voice(self):
        bridge=object.__new__(BrainBridge);queue=asyncio.Queue()
        bridge.gateway=SimpleNamespace(presentation_queue=queue,
            ledger=SimpleNamespace(get_task=lambda tid:SimpleNamespace(status='completed')),
            pending_deliveries=lambda owner:[])
        bridge.owner='owner';bridge.progress_voice=True;bridge.progress_pending={};bridge.last_progress_voice=0
        bridge.pending={};bridge.turn_calls={'turn':'call'};bridge.task_calls={'task':'call'}
        bridge.emit=AsyncMock();bridge.append_context=AsyncMock();bridge.safe_pause=lambda:True
        queue.put_nowait({'kind':'coordinator_plan','turn_id':'turn','event_id':'plan','steps':['Read']})
        await bridge.progress_tick();bridge.append_context.assert_not_awaited()
        self.assertFalse(bridge.progress_pending)
