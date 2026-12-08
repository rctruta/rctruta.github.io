"""Check release authorization and immutable action references."""
import re
import unittest

import yaml

from . import ROOT


class TestReleaseWorkflow(unittest.TestCase):
    def setUp(self):
        self.workflow = yaml.load((ROOT / '.github/workflows/test.yaml').read_text(), Loader=yaml.BaseLoader)  # noqa: S506 (BaseLoader loads strings only)

    def test_deployment_requires_successful_main_build(self):
        deploy = self.workflow['jobs']['deploy']
        self.assertEqual(['test', 'security'], deploy['needs'])
        self.assertEqual("github.event_name == 'push' && github.ref == 'refs/heads/main'", deploy['if'])
        steps = self.workflow['jobs']['test']['steps']
        upload = next(step for step in steps if 'upload-pages-artifact@' in step.get('uses', ''))
        self.assertEqual('dist', upload['with']['path'])
        self.assertLess(
            next(i for i, step in enumerate(steps) if step.get('name') == 'Refuse stale committed output'),
            steps.index(upload),
        )

    def test_action_references_are_immutable(self):
        sha_ref = r'[a-zA-Z0-9_.-]+/[a-zA-Z0-9_./-]+@[0-9a-f]{40}'
        for workflow_path in sorted((ROOT / '.github' / 'workflows').glob('*.y*ml')):
            workflow = yaml.safe_load(workflow_path.read_text())
            for job in workflow['jobs'].values():
                if 'uses' in job:
                    self.assertTrue(re.fullmatch(sha_ref, job['uses']), job['uses'])
                for step in job.get('steps', []):
                    if 'uses' in step:
                        self.assertTrue(re.fullmatch(sha_ref, step['uses']), step['uses'])

    def test_sync_oss_workflow_uses_pat_and_least_privilege(self):
        sync = yaml.safe_load((ROOT / '.github/workflows/sync-oss.yml').read_text())
        self.assertEqual({'contents': 'read'}, sync['permissions'])
        steps = sync['jobs']['sync']['steps']
        guard = next(step for step in steps if step.get('name') == 'Verify SYNC_OSS_TOKEN secret is configured')
        create_pr = next(step for step in steps if 'peter-evans/create-pull-request@' in step.get('uses', ''))
        self.assertLess(steps.index(guard), steps.index(create_pr))
        self.assertEqual('${{ secrets.SYNC_OSS_TOKEN }}', create_pr['with']['token'])
