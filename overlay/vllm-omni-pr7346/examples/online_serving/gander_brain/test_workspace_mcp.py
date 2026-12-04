import tempfile
import unittest
from pathlib import Path

from workspace_mcp import Workspace


class WorkspaceMCPTests(unittest.TestCase):
    def test_create_read_replace_and_syntax(self):
        with tempfile.TemporaryDirectory() as path:
            ws = Workspace(path, True)
            ws.call("mkdir", {"path": "src"})
            created = ws.call("write_text", {"path": "src/sample.py", "content": "x = 1\n"})
            self.assertTrue(created["created"])
            self.assertEqual(ws.call("check_python", {"path":"src/sample.py"})["syntax"], "valid")
            read = ws.call("read_text", {"path":"src/sample.py"})
            self.assertEqual(read["content"], "x = 1\n")
            with self.assertRaises(FileExistsError):
                ws.call("write_text", {"path":"src/sample.py", "content":"x=2"})
            with self.assertRaisesRegex(ValueError, "changed"):
                ws.call("write_text", {"path":"src/sample.py", "content":"x=2", "expected_sha256":"wrong"})
            ws.call("write_text", {"path":"src/sample.py", "content":"x=2", "expected_sha256":read["sha256"]})
            self.assertEqual(Path(path,"src/sample.py").read_text(), "x=2")
            self.assertEqual(ws.call("list_files", {"path":"src"})["entries"][0]["name"], "sample.py")

    def test_read_only_and_no_traversal_or_links(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as other:
            outside = Path(other, "private.txt")
            outside.write_text("private")
            Path(root,"link").symlink_to(outside)
            Path(root,"dirlink").symlink_to(other, target_is_directory=True)
            ws = Workspace(root, True)
            for name in ("../private.txt", str(outside), "link", "dirlink/private.txt"):
                with self.assertRaises((ValueError,OSError)):
                    ws.call("read_text", {"path":name})
            with self.assertRaises((ValueError,OSError)):
                ws.call("write_text", {"path":"dirlink/new.txt", "content":"wrong"})
            with self.assertRaisesRegex(ValueError,"read-only"):
                Workspace(root, False).call("write_text", {"path":"new.txt", "content":"wrong"})
            self.assertFalse(Path(other,"new.txt").exists())

    def test_optional_docx_reader(self):
        from zipfile import ZipFile
        with tempfile.TemporaryDirectory() as root:
            path = Path(root, "report.docx")
            xml = '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>建设目标</w:t></w:r></w:p></w:body></w:document>'
            with ZipFile(path, "w") as archive:
                archive.writestr("word/document.xml", xml)
            self.assertEqual(Workspace(root, False, documents=True).call("read_docx", {"path":"report.docx"})["content"], "建设目标")
            with self.assertRaises(ValueError):
                Workspace(root, False).call("read_docx", {"path":"report.docx"})
            with ZipFile(path, "w") as archive:
                archive.writestr("word/document.xml", "<!DOCTYPE x [<!ENTITY a 'x'>]><x>&a;</x>")
            with self.assertRaises(ValueError):
                Workspace(root, False, documents=True).call("read_docx", {"path":"report.docx"})
