from copy import deepcopy

import pytest

from n8n_local._shared import structural_diff_data
from common.workflow_model import workflow_hash


@pytest.mark.parametrize('empty', [{}, []])
def test_removing_an_empty_unknown_node_parameter_is_visible(empty):
    before = {'name': 'Example', 'nodes': [{'id': 'n', 'name': 'Future Node',
              'type': 'example.future', 'parameters': {'keep': True, 'extension': empty}}],
              'connections': {}, 'settings': {}}
    after = deepcopy(before)
    after['nodes'][0]['parameters'].pop('extension')
    assert workflow_hash(before) != workflow_hash(after)
    changes = structural_diff_data(before, after)['nodes_changed']
    assert len(changes) == 1
    assert changes[0]['changes'] == [{'path': 'parameters.extension', 'side_a': empty, 'side_b': None}]
