"""Scoped text-file tools for the Gander Lean worker.

The worker can inspect and edit the configured workspace without shell
execution. Directory-relative descriptors reject symlinks at every component.
"""
from __future__ import annotations

import argparse
import ast
import contextlib
import hashlib
import json
import os
import stat
import sys
import zipfile
from xml.etree import ElementTree
from pathlib import Path

MAX_BYTES = 256 * 1024
MAX_ENTRIES = 300


def schema(name, description, properties, required):
    return {"name": name, "description": description,
            "inputSchema": {"type": "object", "properties": properties,
                            "required": required, "additionalProperties": False}}


PATH = {"type": "string", "description": "Workspace-relative path, never absolute"}
TOOLS = [
    schema("list_files", "List actual files in a workspace directory.", {"path": PATH}, []),
    schema("read_text", "Read a regular UTF-8 workspace file and its SHA-256 revision.",
           {"path": PATH}, ["path"]),
    schema("write_text", "Create a UTF-8 text/document/source file. To replace an existing file, first read it and supply expected_sha256.",
           {"path": PATH, "content": {"type": "string"}, "expected_sha256": {"type": "string"}}, ["path", "content"]),
    schema("mkdir", "Create a directory inside the workspace; parent must exist.", {"path": PATH}, ["path"]),
    schema("check_python", "Check Python syntax using ast.parse; never executes the source.",
           {"path": PATH}, ["path"]),
]
READ_ONLY = {"list_files", "read_text", "check_python"}
DOCUMENT_TOOL = schema("read_docx", "Read bounded text paragraphs from a workspace Word .docx document.",
                       {"path": PATH}, ["path"])


class Workspace:
    def __init__(self, root, writable, documents=False):
        self.root = Path(root).resolve(strict=True)
        self.writable = writable
        self.documents = documents

    @contextlib.contextmanager
    def directory(self, parts):
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for part in parts:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = child
            yield fd
        finally:
            os.close(fd)

    @staticmethod
    def parts(path, root_allowed=False):
        if not isinstance(path, str) or "\x00" in path or len(path) > 4096:
            raise ValueError("invalid workspace path")
        if path in ("", ".") and root_allowed:
            return []
        parts = path.split("/")
        if not parts or any(p in ("", ".", "..") for p in parts):
            raise ValueError("use a workspace-relative path without traversal")
        return parts

    @staticmethod
    def read(fd, name):
        file_fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(file_fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("only regular single-link files may be read")
            data = stream.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ValueError("file exceeds 256 KiB text-tool limit")
        return data

    @contextlib.contextmanager
    def write_lock(self):
        import fcntl
        with self.directory([]) as fd:
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)

    def call(self, name, args):
        available = TOOLS + ([DOCUMENT_TOOL] if self.documents else [])
        allowed = {tool["name"]: set(tool["inputSchema"]["properties"]) for tool in available}
        if name not in allowed or not isinstance(args, dict) or set(args) - allowed[name]:
            raise ValueError("unsupported tool or arguments")
        if name not in READ_ONLY|{"read_docx"} and not self.writable:
            raise ValueError("workspace tools are read-only")
        if name == "list_files":
            with self.directory(self.parts(args.get("path", ""), True)) as fd:
                entries = []
                names = sorted(os.listdir(fd))
                for entry in names[:MAX_ENTRIES]:
                    info = os.stat(entry, dir_fd=fd, follow_symlinks=False)
                    kind = "directory" if stat.S_ISDIR(info.st_mode) else (
                        "file" if stat.S_ISREG(info.st_mode) and info.st_nlink == 1 else "blocked")
                    entries.append({"name": entry, "type": kind,
                                    "bytes": info.st_size if kind == "file" else None})
                return {"path": args.get("path", ""), "entries": entries, "truncated": len(names) > MAX_ENTRIES}
        parts = self.parts(args.get("path"))
        path = "/".join(parts)
        if name == "read_docx":
            if not path.lower().endswith(".docx"):
                raise ValueError("expected a .docx file")
            with self.directory(parts[:-1]) as fd:
                file_fd=os.open(parts[-1],os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd)
                with os.fdopen(file_fd,"rb") as stream:
                    info=os.fstat(stream.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_size>32*1024*1024:
                        raise ValueError("expected a regular single-link DOCX under 32 MiB")
                    with zipfile.ZipFile(stream) as archive:
                        member=archive.getinfo("word/document.xml")
                        if member.file_size>2*1024*1024:
                            raise ValueError("DOCX document XML exceeds 2 MiB")
                        with archive.open(member) as payload:
                            raw=payload.read(2*1024*1024+1)
            if len(raw)>2*1024*1024 or b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
                raise ValueError("unsupported or oversized document XML")
            root=ElementTree.fromstring(raw.decode("utf-8-sig"))
            ns={"w":"http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
            text="\n".join("".join(t.text or "" for t in p.findall(".//w:t",ns)) for p in root.findall(".//w:p",ns))
            if len(text.encode("utf-8"))>MAX_BYTES:raise ValueError("DOCX extracted text exceeds 256 KiB")
            return {"path":path,"content":text}
        if name in {"read_text", "check_python"}:
            with self.directory(parts[:-1]) as fd:
                data = self.read(fd, parts[-1])
            text = data.decode("utf-8")
            if name == "check_python":
                ast.parse(text, filename=path)
                return {"path": path, "syntax": "valid"}
            return {"path": path, "content": text, "sha256": hashlib.sha256(data).hexdigest()}
        with self.write_lock(), self.directory(parts[:-1]) as fd:
            if name == "mkdir":
                os.mkdir(parts[-1], dir_fd=fd)
                return {"path": path, "created": True}
            content = args.get("content")
            if not isinstance(content, str):
                raise ValueError("content must be text")
            data = content.encode("utf-8")
            if len(data) > MAX_BYTES:
                raise ValueError("content exceeds 256 KiB")
            expected = args.get("expected_sha256")
            if expected is not None:
                previous = self.read(fd, parts[-1])
                if not isinstance(expected, str) or hashlib.sha256(previous).hexdigest() != expected:
                    raise ValueError("file changed; read again before replacing")
            # Publish complete files atomically. Preserve existing files on
            # creation conflicts and reject symlinks before any replacement.
            temp = ".gander-write-" + os.urandom(12).hex()
            out = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd)
            try:
                with os.fdopen(out, "wb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                if expected is None:
                    os.link(temp, parts[-1], src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
                else:
                    os.replace(temp, parts[-1], src_dir_fd=fd, dst_dir_fd=fd)
            finally:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(temp, dir_fd=fd)
            return {"path": path, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                    "created": expected is None}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--documents", action="store_true")
    args = parser.parse_args()
    workspace = Workspace(args.workspace, args.write, args.documents)
    for line in sys.stdin:
        request = {}
        try:
            request = json.loads(line)
            if "id" not in request:
                continue
            method, params = request.get("method"), request.get("params") or {}
            if method == "initialize":
                result = {"protocolVersion": params.get("protocolVersion", "2024-11-05"),
                          "capabilities": {"tools": {}}, "serverInfo": {"name": "gander-workspace", "version": "1.0"}}
            elif method == "tools/list":
                result = {"tools": [t for t in TOOLS if args.write or t["name"] in READ_ONLY]
                          + ([DOCUMENT_TOOL] if args.documents else [])}
            elif method == "tools/call":
                try:
                    value = workspace.call(params.get("name"), params.get("arguments") or {})
                    result = {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}]}
                except (OSError, ValueError, SyntaxError, UnicodeError, zipfile.BadZipFile, ElementTree.ParseError, KeyError) as exc:
                    result = {"isError": True, "content": [{"type": "text", "text": str(exc)}]}
            elif method == "ping":
                result = {}
            else:
                raise ValueError("unsupported method")
            response = {"jsonrpc": "2.0", "id": request["id"], "result": result}
        except (ValueError, TypeError, KeyError) as exc:
            response = {"jsonrpc": "2.0", "id": request.get("id"),
                        "error": {"code": -32602, "message": str(exc)}}
        print(json.dumps(response, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
