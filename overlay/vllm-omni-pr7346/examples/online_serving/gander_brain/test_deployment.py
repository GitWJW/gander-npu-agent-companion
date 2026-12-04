import tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from deployment import deployment_os,codex_binary,platform_instructions
from server import parser

class DeploymentTests(unittest.TestCase):
    def test_auto_and_explicit_platform(self):
        self.assertEqual(deployment_os('auto','Windows'),'windows')
        self.assertEqual(deployment_os('linux','Linux'),'linux')
        with self.assertRaises(ValueError):deployment_os('linux','Windows')
        with self.assertRaises(ValueError):deployment_os('windows','Linux')

    def test_default_arguments_remain_compatible(self):
        args=parser().parse_args(['--model','gander','--ref-audio','voice.wav','--workspace','.'])
        self.assertEqual(args.deployment_os,'auto');self.assertEqual(args.brain_mode,'lean')
        self.assertEqual(args.sandbox,'read-only');self.assertEqual(args.max_sessions,1)

    def test_native_windows_exe_and_npm_vendor(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);exe=root/'codex.exe';exe.touch()
            self.assertEqual(codex_binary(str(exe),'windows'),str(exe.resolve()))
            exe.unlink();shim=root/'codex.cmd';shim.touch()
            bundled=root/'node_modules/@openai/codex/vendor/x86_64-pc-windows-msvc/codex/codex.exe'
            bundled.parent.mkdir(parents=True);bundled.touch()
            with patch('deployment.shutil.which',return_value=None),patch('deployment.platform.machine',return_value='AMD64'):
                self.assertEqual(codex_binary(str(shim),'windows'),str(bundled.resolve()))
            bundled.unlink()
            with patch('deployment.shutil.which',return_value=None):
                with self.assertRaises(ValueError):codex_binary(str(shim),'windows')

    def test_linux_binary_and_execution_instructions(self):
        self.assertEqual(codex_binary('custom-codex','linux'),'custom-codex')
        text=platform_instructions('windows',r'D:\My Workspace')
        self.assertIn('PowerShell',text);self.assertIn(r'D:\My Workspace',text)
        self.assertIn('remote model server OS does not determine',text)
