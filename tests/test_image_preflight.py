import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
from scripts.run_simulation import SimulationPaths, SimulationRunner, UserFacingError

class ImagePreflightTest(unittest.TestCase):
    def runner(self, images):
        lab = Path(__file__).resolve().parents[1]
        runner = SimulationRunner(1, 'image-test', SimulationPaths(lab.parent, lab, lab / 'results-test', Path('warnet')))
        runner.commands = Mock()
        runner.commands.output.return_value = json.dumps({'items': [{'metadata': {'name': 'minikube'}, 'status': {'images': [{'names': images}]}}]})
        return runner

    def test_missing_node_images_rejected_before_deploy(self):
        runner = self.runner(['python:3.12-alpine'])
        with self.assertRaisesRegex(UserFacingError, 'minikube image load'):
            runner._check_local_images()
        runner.commands.run.assert_not_called()

    def test_normalized_docker_hub_names_accepted(self):
        self.runner(['docker.io/library/bip324-traffic-lab-bitcoin:31.99.0-baseline',
                     'docker.io/library/bip324-traffic-lab-torrent:2.0.11'])._check_local_images()

    def test_randomized_image_must_also_exist(self):
        runner = self.runner(['bip324-traffic-lab-bitcoin:31.99.0-baseline', 'bip324-traffic-lab-torrent:2.0.11'])
        runner.bitcoin_image = 'bip324-traffic-lab-bitcoin:31.99.0-randomize'
        with self.assertRaisesRegex(UserFacingError, '31.99.0-randomize'):
            runner._check_local_images()

    @patch('scripts.run_simulation.shutil.which', return_value='/usr/bin/minikube')
    def test_minikube_inventory_overrides_stale_kubelet_status(self, _which):
        runner = self.runner([])
        nodes = json.loads(runner.commands.output.return_value)
        nodes['items'][0]['metadata']['labels'] = {'minikube.k8s.io/name': 'lab-profile'}
        runner.commands.output.side_effect = [json.dumps(nodes),
            'docker.io/library/bip324-traffic-lab-bitcoin:31.99.0-baseline\n'
            'docker.io/library/bip324-traffic-lab-torrent:2.0.11\n']
        runner._check_local_images()
        runner.commands.output.assert_called_with('minikube', '-p', 'lab-profile', 'image', 'ls')
