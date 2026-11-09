"""Make shortcuts use the saved guarded installer, never implicit live Compose."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO=Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which('make'), 'Make entrypoint checks require host make')
class MaintenanceEntrypointsTest(unittest.TestCase):
    def setUp(self):
        self.temporary=tempfile.TemporaryDirectory(prefix='tweetmapper-make-entrypoints-')
        self.addCleanup(self.temporary.cleanup)
        self.root=Path(self.temporary.name)
        self.record=self.root/'calls.jsonl'
        self.python=self.root/'fake-python'
        self.python.write_text(f'#!{sys.executable}\nimport json,os,sys\nwith open(os.environ["MAINTENANCE_TEST_CALLS"],"a") as stream: stream.write(json.dumps(sys.argv[1:])+"\\n")\nsys.exit(int(os.environ.get("MAINTENANCE_TEST_EXIT","0")))\n')
        self.python.chmod(0o755)
        self.env={**os.environ,'MAINTENANCE_TEST_CALLS':str(self.record)}

    def run_make(self,target,config=None,*,dry=False):
        arguments=['make','--no-print-directory','-f',str(REPO/'Makefile')]
        if dry:arguments+=['--dry-run']
        arguments+=[target,'PYTHON='+str(self.python)]
        if config is not None:arguments+=['SETUP_CONFIG='+str(config)]
        return subprocess.run(arguments,cwd=self.root,env=self.env,text=True,capture_output=True)

    def test_lifecycle_commands_preserve_selected_saved_configuration_and_guarded_actions(self):
        settings=self.root/'chosen installation'/'settings.json'
        settings.parent.mkdir();settings.write_text('{"volume_name":"retain-this-existing-volume"}')
        for target,action in [('up','start'),('down','stop'),('clean','stop'),('logs','logs')]:
            with self.subTest(target=target):
                result=self.run_make(target,settings)
                self.assertEqual(result.returncode,0,result.stderr)
                call=json.loads(self.record.read_text().splitlines()[-1])
                self.assertEqual(call,['setup.py','--config',str(settings),'--action',action,'--yes','--no-banner'])
                self.assertNotIn('docker compose',result.stdout)
        self.assertEqual(json.loads(settings.read_text())['volume_name'],'retain-this-existing-volume')

    def test_missing_settings_fail_before_python_or_docker_with_setup_guidance(self):
        for target in ['up','down','clean','logs']:
            with self.subTest(target=target):
                result=self.run_make(target)
                self.assertNotEqual(result.returncode,0)
                self.assertIn('Run make setup',result.stderr)
                self.assertIn('SETUP_CONFIG=',result.stderr)
                self.assertFalse(self.record.exists())

    def test_default_saved_settings_path_is_used_and_installer_rejection_propagates(self):
        settings=self.root/'.tweetmapper/settings.json';settings.parent.mkdir();settings.write_text('{}')
        self.env['MAINTENANCE_TEST_EXIT']='7'
        result=self.run_make('up')
        self.assertNotEqual(result.returncode,0)
        self.assertEqual(json.loads(self.record.read_text().splitlines()[0])[1:3],['--config','.tweetmapper/settings.json'])
        self.assertNotIn('docker compose',result.stdout)

    def test_build_and_runtime_verification_never_invoke_live_up_stop_or_down(self):
        for target in ['build','test-docker']:
            with self.subTest(target=target):
                result=self.run_make(target,dry=True)
                self.assertEqual(result.returncode,0,result.stderr)
                self.assertIn('docker compose --env-file .env -f docker/docker-compose.yml build',result.stdout)
                self.assertNotIn('setup.py',result.stdout)
                self.assertNotRegex(result.stdout,r'\b(?:up|down|stop|restart)\b')
                if target=='test-docker':self.assertIn('scripts/verify_docker_runtime.py',result.stdout)


if __name__=='__main__':unittest.main()
