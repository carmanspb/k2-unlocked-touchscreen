"""Feature packaging and checked-in verification fixtures survive relocation."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[4]
sys.path.insert(0,str(ROOT))


class FeatureLayout(unittest.TestCase):
    def test_service_imports_from_installed_directory_layout(self):
        with tempfile.TemporaryDirectory() as directory:
            stage=Path(directory)
            shutil.copytree(ROOT/'backend',stage/'backend',ignore=shutil.ignore_patterns('__pycache__'))
            shutil.copytree(ROOT/'features',stage/'features',ignore=shutil.ignore_patterns('__pycache__','verification','ui'))
            code='import sys;sys.path.insert(0,sys.argv[1]);import service;assert service.BedScrewWizard.__module__ == "features.bed_screw_adjust.wizard"'
            result=subprocess.run([sys.executable,'-c',code,str(stage/'backend')],cwd=directory,
                                  env=dict(os.environ,PYTHONDONTWRITEBYTECODE='1'),capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)

    def test_service_without_compiled_feature_has_inert_adapter(self):
        with tempfile.TemporaryDirectory() as directory:
            stage=Path(directory)
            shutil.copytree(ROOT/'backend',stage/'backend',ignore=shutil.ignore_patterns('__pycache__'))
            shutil.copytree(ROOT/'features/cartographer-toggle',stage/'features/cartographer-toggle',ignore=shutil.ignore_patterns('__pycache__','tests','screenshots'))
            code="import sys\nsys.path.insert(0,sys.argv[1])\nimport service\nw=service.BedScrewWizard(None,None,None,None)\nassert not w.snapshot()['enabled']\nw.abort()\nw.abandon()\ntry:\n    w.claim('test')\nexcept ValueError:\n    pass\nelse:\n    raise AssertionError('disabled feature accepted a session')\nassert not any(n.startswith('features.bed_screw_adjust') for n in sys.modules)\n"
            result=subprocess.run([sys.executable,'-c',code,str(stage/'backend')],cwd=directory,
                                  env=dict(os.environ,PYTHONDONTWRITEBYTECODE='1'),capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)

    def test_runtime_feature_inputs_are_fingerprinted_but_run_reports_are_not(self):
        spec=importlib.util.spec_from_file_location('feature_package_check',ROOT/'installation/validate_package.py')
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as directory:
            context=Path(directory);(context/'VERSION').write_text('test');(context/'install.sh').write_text('test')
            files=module.source_inputs(ROOT,context)
        self.assertIn('touchscreen/features/bed_screw_adjust/solver.py',files)
        self.assertIn('touchscreen/features/bed_screw_adjust/ui/wizard.c',files)
        self.assertFalse(any('/verification/' in name for name in files))

    def test_bundled_synthetic_meshes_match_scenario_suite(self):
        from features.bed_screw_adjust.verification.run_simulations import CASES,run_case
        path=ROOT/'features/bed_screw_adjust/verification/data'
        fixture=json.loads((path/'baseline-meshes.json').read_text())
        self.assertEqual({c.name for c in CASES},{item['name'] for item in fixture['surfaces']})
        self.assertEqual(len(fixture['xy']),fixture['grid_count']**2)
        for surface in fixture['surfaces']:
            self.assertEqual(len(surface['z']),len(fixture['xy']))
            self.assertEqual(len(surface['measured_z']),len(fixture['xy']))
        # The launcher consumes the stored starting mesh, not a second copy.
        case=next(c for c in CASES if c.name=='tilted_bowl')
        result=run_case(case)
        stored=next(s for s in fixture['surfaces'] if s['name']==case.name)
        self.assertEqual(result['initial_z'],stored['z'])
        self.assertLess(result['final_range_mm'],result['initial_range_mm'])


if __name__=='__main__':unittest.main()
