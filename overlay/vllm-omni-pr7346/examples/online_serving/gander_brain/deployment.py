"""Local execution platform configuration; remote model OS is independent."""
import asyncio
import os
import platform
from pathlib import Path
import shutil


def deployment_os(value='auto',system=None):
    actual={'Windows':'windows','Linux':'linux'}.get(system or platform.system())
    if value not in {'auto','windows','linux'}:raise ValueError('deployment-os must be auto, windows or linux')
    if actual is None:raise ValueError('This deployment supports Windows and Linux hosts')
    if value!='auto' and value!=actual:
        raise ValueError(f'Declared deployment OS {value} does not match local host {actual}; this is not the model server OS')
    return actual


def local_path(value):
    return Path(os.path.expandvars(str(value))).expanduser().resolve(strict=True)


def codex_binary(value,system):
    if system!='windows':return value
    value=os.path.expandvars(str(value))
    candidate=Path(value).expanduser()
    found=str(candidate.resolve()) if candidate.is_file() else shutil.which(value)
    if found and Path(found).suffix.lower()=='.exe':return found
    native=shutil.which('codex.exe') if value=='codex' else None
    if native:return native
    # npm's shim cannot be executed safely as a native stdio subprocess. Locate
    # its packaged executable without invoking cmd.exe or interpolating a shell command.
    if found and Path(found).suffix.lower() in {'.cmd','.bat'}:
        packages=Path(found).parent/'node_modules'/'@openai'
        candidates=[]
        for scope in (packages,packages/'codex'/'node_modules'/'@openai'):
            for name in ('codex','codex-win32-x64','codex-win32-arm64'):
                vendor=scope/name/'vendor'
                if vendor.is_dir():candidates.extend(vendor.rglob('codex.exe'))
        arch='aarch64' if platform.machine().lower() in {'arm64','aarch64'} else 'x86_64'
        matching=[path for path in candidates if arch in str(path)]
        if len(matching)==1:return str(matching[0].resolve())
        if len(candidates)==1 and not any(tag in str(candidates[0]) for tag in ('aarch64','x86_64')):
            return str(candidates[0].resolve())
    raise ValueError('Windows requires a native codex.exe; set --codex-bin to its absolute path (.cmd/.bat shims are not launched)')


def platform_instructions(system,workspace):
    if system is None:return ''
    if system=='windows':
        return ('\nLocal task runtime OS: Windows. Workspace: '+str(workspace)+'. '
                'Use Windows paths and Windows-compatible tools/PowerShell commands. '
                'Do not assume /bin/bash, pwd or ls exists. The remote model server OS does not determine the task execution OS. '
                'Stay within the configured workspace and sandbox; do not change sandbox permissions.')
    return '\nLocal task runtime OS: Linux. Workspace: '+str(workspace)+'. Preserve the configured workspace and sandbox.'


def configure_asyncio(system):
    if system=='windows' and hasattr(asyncio,'WindowsProactorEventLoopPolicy'):
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
