"""UI-only workspace access; separate from Brain tool execution."""
import os
from pathlib import Path
import tempfile
from fastapi import HTTPException, Request
from fastapi.responses import FileResponse


def install_workspace_routes(app, workspace, upload_enabled=False):
    root=Path(workspace).resolve(strict=True)

    def resolve(path):
        relative=Path(path)
        if relative.is_absolute():raise HTTPException(400,'Use a workspace-relative path')
        try:target=(root/relative).resolve()
        except (OSError,RuntimeError) as exc:raise HTTPException(400,'Cannot resolve workspace path') from exc
        if not target.is_relative_to(root):raise HTTPException(403,'Path is outside the workspace')
        return target

    @app.get('/brain/workspace')
    def listing(path: str=''):
        target=resolve(path)
        if not target.is_dir():raise HTTPException(404,'Directory not found')
        entries=[]
        for entry in sorted(target.iterdir(),key=lambda p:(not p.is_dir(),p.name.casefold())):
            try:
                if not entry.resolve().is_relative_to(root):kind='blocked'
                else:kind='directory' if entry.is_dir() else 'file' if entry.is_file() else 'unavailable'
            except (OSError,RuntimeError):kind='unavailable'
            try:size=entry.stat().st_size if kind=='file' else None
            except OSError:size=None;kind='unavailable'
            entries.append({'name':entry.name,'type':kind,'size':size})
        return {'workspace':str(root),'path':'' if target==root else target.relative_to(root).as_posix(),
                'entries':entries,'upload_enabled':upload_enabled}

    @app.get('/brain/workspace/file')
    def download(path: str):
        target=resolve(path)
        if not target.is_file():raise HTTPException(404,'File not found')
        return FileResponse(target,filename=target.name,media_type='application/octet-stream',
                            headers={'Cache-Control':'no-store'})

    @app.post('/brain/workspace/upload')
    async def upload(request: Request, name: str, path: str=''):
        if not upload_enabled:raise HTTPException(403,'Workspace uploads are disabled')
        if not name or name in {'.','..'} or any(c in name for c in '/\\:'):
            raise HTTPException(400,'Invalid filename')
        directory=resolve(path)
        if not directory.is_dir():raise HTTPException(404,'Directory not found')
        target=resolve(str(Path(path)/name))
        temp=None
        try:
            with tempfile.NamedTemporaryFile(dir=directory,prefix='.gander-upload-',delete=False) as output:
                temp=Path(output.name);size=0
                async for chunk in request.stream():
                    size+=len(chunk)
                    if size>20*1024*1024:raise HTTPException(413,'Maximum upload size is 20 MiB')
                    output.write(chunk)
            try:os.link(temp,target)  # atomic publication, never overwrite existing files
            except FileExistsError as exc:raise HTTPException(409,'File already exists') from exc
            return {'name':name,'bytes':size,'path':path}
        finally:
            if temp is not None:temp.unlink(missing_ok=True)
