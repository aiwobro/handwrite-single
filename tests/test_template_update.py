import copy
import json
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import yaml
import test_template_editor as helpers
from template_fields import fields_for_preset


class TemplateUpdateTests(unittest.TestCase):
    setUp = helpers.TemplateEditorTests.setUp
    tearDown = helpers.TemplateEditorTests.tearDown
    token = helpers.TemplateEditorTests.token
    post = helpers.TemplateEditorTests.post
    login = helpers.TemplateEditorTests.login

    def saved(self):
        self.login()
        self.assertEqual(self.post('save').status_code, 200)
        loaded = self.post('load', {'id': self.data['id']})
        self.assertEqual(loaded.status_code, 200)
        return loaded.json

    def test_update_backup_revision_and_cache_path(self):
        loaded = self.saved()
        registry = self.root / 'paper_presets.yaml'
        original = registry.read_bytes()
        data = copy.deepcopy(loaded['draft'])
        data.update(revision=loaded['revision'], display_name='修改后的模板',
                    paper_size=dict(width_mm=297, height_mm=210))
        response = self.post('update', data)
        self.assertEqual(response.status_code, 200, response.text)
        new = yaml.safe_load(registry.read_text())['test_paper']
        self.assertIn('/revisions/', new['front']['bg_file'])
        self.assertTrue((self.root / new['front']['bg_file']).is_file())
        self.assertEqual(new['front']['bg_file'], new['back']['bg_file'])
        self.assertTrue(fields_for_preset(new))
        backups = list((self.root / '.template_backups/test_paper').glob('*.zip'))
        self.assertEqual(len(backups), 1)
        with ZipFile(backups[0]) as archive:
            self.assertEqual(archive.read('paper_presets.yaml'), original)
            self.assertIn('images/front.png', archive.namelist())
        again = self.post('load', {'id': 'test_paper'}).json
        self.assertEqual(again['draft']['display_name'], '修改后的模板')
        self.assertEqual(again['draft']['paper_size'], dict(width_mm=297, height_mm=210))
        self.assertEqual(new['paper_size'], again['draft']['paper_size'])
        self.assertEqual(again['revision'], response.json['revision'])
        self.assertNotEqual(again['revision'], loaded['revision'])
        self.assertEqual(self.post('update', data).status_code, 409)
        data['revision'] = again['revision']
        self.assertEqual(self.post('update', data).status_code, 200)
        # 旧图片没有覆盖或删除，正在生成的任务仍可读取。
        self.assertTrue((self.root / new['front']['bg_file']).exists())

    def test_legacy_listing_auth_and_save_as(self):
        self.assertEqual(self.post('list', {}).status_code, 401)
        loaded = self.saved()
        registry = self.root / 'paper_presets.yaml'
        entries = yaml.safe_load(registry.read_text())
        entries['legacy'] = {'display_name': '旧模板', 'front': {}, 'back': {}}
        registry.write_text(yaml.safe_dump(entries), 'utf-8')
        listed = self.post('list', {}).json['templates']
        self.assertEqual({i['id']: i['editable'] for i in listed}, {'legacy': False, 'test_paper': True})
        self.assertEqual(self.post('load', {'id': 'legacy'}).status_code, 400)
        self.assertEqual(self.post('load', {'id': '../escape'}).status_code, 404)
        data = copy.deepcopy(loaded['draft'])
        data['id'] = 'copy_paper'
        self.assertEqual(self.post('save', data).status_code, 200)
        self.assertEqual(self.post('save', loaded['draft']).status_code, 409)
        self.assertEqual(self.post('update', loaded['draft']).status_code, 400)

    def test_custom_fields_survive_edit_reload_and_export(self):
        self.data['fields'] = [dict(id='weather', label='天气状况', type='textarea',
                                   required=True, max_length=80, placeholder='晴')]
        self.data['sides']['front']['meta'] = {'weather': dict(x=50, y=100, width=300, height=80)}
        loaded = self.saved()
        data = copy.deepcopy(loaded['draft'])
        data['fields'][0]['label'] = '天气与温度'
        data['revision'] = loaded['revision']
        self.assertEqual(self.post('update', data).status_code, 200)
        latest = self.post('load', {'id': 'test_paper'}).json['draft']
        self.assertEqual(latest['fields'][0]['id'], 'weather')
        self.assertEqual(latest['fields'][0]['label'], '天气与温度')
        self.assertEqual(self.post('preview', latest).status_code, 200)
        self.assertEqual(self.post('export', latest).status_code, 200)

    def test_failed_publish_keeps_old_registry(self):
        loaded = self.saved()
        registry = self.root / 'paper_presets.yaml'
        original = registry.read_bytes()
        data = dict(loaded['draft'], revision=loaded['revision'])
        with patch('template_editor.os.replace', side_effect=OSError('simulated failure')):
            self.assertEqual(self.post('update', data).status_code, 500)
        self.assertEqual(registry.read_bytes(), original)
        self.assertEqual(self.post('load', {'id': 'test_paper'}).json['revision'], loaded['revision'])

    def test_wrapped_registry_and_external_change_conflict(self):
        loaded = self.saved()
        registry = self.root / 'paper_presets.yaml'
        entries = yaml.safe_load(registry.read_text())
        registry.write_text(yaml.safe_dump({'paper_presets': entries, 'other': 'retain'}), 'utf-8')
        data = dict(loaded['draft'], revision=loaded['revision'])
        self.assertEqual(self.post('update', data).status_code, 200)
        self.assertEqual(yaml.safe_load(registry.read_text())['other'], 'retain')
        latest = self.post('load', {'id': 'test_paper'}).json
        content = yaml.safe_load(registry.read_text())
        content['paper_presets']['test_paper']['display_name'] = '其他管理员修改'
        registry.write_text(yaml.safe_dump(content), 'utf-8')
        self.assertEqual(self.post('update', dict(latest['draft'], revision=latest['revision'])).status_code, 409)


if __name__ == '__main__':
    unittest.main()
