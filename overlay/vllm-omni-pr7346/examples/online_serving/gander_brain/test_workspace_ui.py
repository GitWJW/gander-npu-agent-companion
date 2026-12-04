from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from fastapi import FastAPI, HTTPException
from workspace_ui import install_workspace_routes


class WorkspaceUiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        (self.root/'proof.txt').write_text('original',encoding='utf-8')
        self.app=FastAPI();install_workspace_routes(self.app,self.root,True)
        self.routes={r.path:r.endpoint for r in self.app.routes if r.path.startswith('/brain/')}

    async def asyncTearDown(self):self.tmp.cleanup()

    def request(self,body):
        async def stream():yield body
        return SimpleNamespace(stream=stream)

    async def test_upload_and_no_overwrite(self):
        upload=self.routes['/brain/workspace/upload']
        await upload(self.request(b'new file'),name='uploaded.txt',path='')
        self.assertEqual((self.root/'uploaded.txt').read_bytes(),b'new file')
        with self.assertRaises(HTTPException) as error:await upload(self.request(b'replace'),name='proof.txt',path='')
        self.assertEqual(error.exception.status_code,409)
        self.assertEqual((self.root/'proof.txt').read_text(),'original')
        self.assertFalse(list(self.root.glob('.gander-upload-*')))

    async def test_binary_unicode_and_nested_upload(self):
        folder=self.root/'附件';folder.mkdir()
        content=bytes(range(256))
        upload=self.routes['/brain/workspace/upload']
        first=await upload(self.request(content),name='示例 附件.pdf',path='附件')
        await upload(self.request(b'hello'),name='第二份.txt',path='附件')
        self.assertEqual(first['bytes'],len(content))
        self.assertEqual((folder/'示例 附件.pdf').read_bytes(),content)
        self.assertEqual({item['name'] for item in self.routes['/brain/workspace']('附件')['entries']},
                         {'示例 附件.pdf','第二份.txt'})
        self.assertEqual(self.routes['/brain/workspace/file']('附件/示例 附件.pdf').path,
                         folder/'示例 附件.pdf')

    def test_unresolvable_directory_returns_controlled_error(self):
        with patch('pathlib.Path.resolve',side_effect=RuntimeError('symlink loop')):
            with self.assertRaises(HTTPException) as error:self.routes['/brain/workspace'](path='loop')
        self.assertEqual(error.exception.status_code,400)

    async def test_paths_symlinks_and_size_limit(self):
        listing=self.routes['/brain/workspace'];download=self.routes['/brain/workspace/file']
        for target in ('../outside.txt',str(self.root.parent/'outside.txt')):
            with self.assertRaises(HTTPException):download(path=target)
        with self.assertRaises(HTTPException):await self.routes['/brain/workspace/upload'](self.request(b'data'),name='../bad',path='')
        with self.assertRaises(HTTPException) as limit:
            await self.routes['/brain/workspace/upload'](self.request(b'x'*(20*1024*1024+1)),name='huge.txt',path='')
        self.assertEqual(limit.exception.status_code,413)
        self.assertFalse((self.root/'huge.txt').exists())
        self.assertFalse(list(self.root.glob('.gander-upload-*')))
        self.assertEqual(listing(path='')['path'],'')
