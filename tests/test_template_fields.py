import copy
import io
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image, ImageChops
import yaml

from app import app
from handwrite import HandWriter
from template_fields import fields_for_preset, validate_fields, values_from_form, uses_legacy_date
from template_editor import parse_template
import test_template_editor as editor_tests
from test_template_editor import sample, ROOT


def weather_template():
    data = sample()
    data['fields'] = [dict(id='weather', label='天气状况', type='text', required=True,
                           max_length=30, placeholder='晴，25℃')]
    data['sides']['front']['meta'] = {'weather': dict(x=30, y=100, width=400, height=80)}
    return data


class FieldSchemaTests(unittest.TestCase):
    def test_legacy_and_empty_templates(self):
        self.assertEqual(fields_for_preset({'front': {'meta_position': {}}}), [])
        self.assertEqual(fields_for_preset({'front': {'meta_position': {'placeholder': {}}}}), [])
        self.assertEqual(fields_for_preset({'front': {'meta_position': {'chairperson': {}}}})[0]['label'], '主持人')

    def test_invalid_definitions(self):
        field = weather_template()['fields'][0]
        for changes in ({'id': 'body'}, {'id': '__proto__'}, {'id': 'constructor'}, {'id': 'bad key'},
                        {'label': ''}, {'type': 'html'}, {'required': 'yes'}, {'max_length': True},
                        {'max_length': 2001}, {'placeholder': 'x' * 201}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                validate_fields([{**field, **changes}])
        with self.assertRaises(ValueError):
            validate_fields([field, field])
        with self.assertRaises(ValueError):
            validate_fields([field] * 41)

    def test_template_field_position_matching(self):
        data = weather_template()
        _, preset, _ = parse_template(data)
        self.assertEqual(fields_for_preset(preset)[0]['id'], 'weather')
        self.assertEqual(preset['back']['meta_position'], {})
        for key in ('missing', 'chairperson'):
            invalid = copy.deepcopy(data)
            invalid['sides']['front']['meta'] = {key: data['sides']['front']['meta']['weather']}
            with self.assertRaises(ValueError):
                parse_template(invalid)
        invalid = copy.deepcopy(preset)
        invalid['fields'] = []
        with self.assertRaises(ValueError):
            fields_for_preset(invalid)

    def test_values_and_template_isolation(self):
        _, preset, _ = parse_template(weather_template())
        values = {'meta:test_paper:weather': '晴', 'meta:other:weather': '雨', 'unknown': '不应渲染'}
        self.assertEqual(values_from_form(values, 'test_paper', preset), {'weather': '晴'})
        for value in ('', 'x' * 31, '晴\n雨'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                values_from_form({'meta:test_paper:weather': value}, 'test_paper', preset)
        preset['fields'][0]['type'] = 'textarea'
        self.assertEqual(values_from_form({'meta:test_paper:weather': '晴\n雨'}, 'test_paper', preset)['weather'], '晴\n雨')

    def test_saved_template_keeps_date_picker(self):
        data = sample()
        data['sides']['front']['meta'] = {key: dict(x=50, y=100, width=100, height=40)
                                        for key in ('year', 'month', 'day')}
        _, old, _ = parse_template(data)
        data['fields'] = fields_for_preset(old)
        data['fields'][0]['required'] = True
        _, updated, _ = parse_template(data)
        self.assertTrue(uses_legacy_date(old))
        self.assertTrue(uses_legacy_date(updated))
        self.assertEqual(values_from_form({'meta:test_paper:meeting_date': '2026-09-14',
                                          'meta:test_paper:year': '1999'}, 'test_paper', updated),
                         dict(year='2026', month='9', day='14'))
        with self.assertRaises(ValueError):
            values_from_form({'meta:test_paper:meeting_date': ''}, 'test_paper', updated)
        with app.test_client() as client, patch('app._load_web_config', return_value={
                'paper_type': 'test_paper', 'paper_presets': {'test_paper': updated}}):
            page = editor_tests.PageMarkup(client.get('/').text)
        inputs = [attrs for tag, attrs in page.elements if tag == 'input']
        date_input = next(attrs for attrs in inputs if attrs.get('name') == 'meta:test_paper:meeting_date')
        self.assertEqual(date_input['type'], 'date')
        self.assertIn('required', date_input)
        self.assertFalse(any(attrs.get('name') in ['meta:test_paper:' + key for key in ('year', 'month', 'day')]
                             for attrs in inputs))
        del updated['front']['meta_position']['day']
        updated['fields'] = updated['fields'][:2]
        self.assertFalse(uses_legacy_date(updated))

    def test_legacy_scoped_date(self):
        preset = {'front': {'meta_position': {key: {} for key in ('year', 'month', 'day')}}}
        self.assertEqual(values_from_form({'meta:p:meeting_date': '2026-02-03'}, 'p', preset),
                         dict(year='2026', month='2', day='3'))
        self.assertEqual(values_from_form({'meta:p:meeting_date': ''}, 'p', preset), dict(year='', month='', day=''))
        with self.assertRaises(ValueError):
            values_from_form({'meta:p:meeting_date': '2026-02-30'}, 'p', preset)


class DynamicEditorTests(unittest.TestCase):
    setUp = editor_tests.TemplateEditorTests.setUp
    tearDown = editor_tests.TemplateEditorTests.tearDown
    token = editor_tests.TemplateEditorTests.token
    post = editor_tests.TemplateEditorTests.post
    login = editor_tests.TemplateEditorTests.login

    def test_custom_export_save_and_preview(self):
        self.data = weather_template()
        self.login()
        response = self.post('preview')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Image.open(io.BytesIO(response.data)).size, (500, 700))
        response = self.post('export')
        self.assertEqual(response.status_code, 200)
        with ZipFile(io.BytesIO(response.data)) as archive:
            preset = yaml.safe_load(archive.read('paper_presets.yaml'))['test_paper']
            self.assertEqual(preset['fields'][0]['label'], '天气状况')
            import json
            _, imported, _ = parse_template(json.loads(archive.read('editor.json')))
            self.assertEqual(imported, preset)
        response = self.post('save')
        self.assertEqual(response.status_code, 200)
        saved = yaml.safe_load((self.root / 'paper_presets.yaml').read_text())
        self.assertEqual(saved['test_paper']['fields'], preset['fields'])

    def test_custom_field_really_renders(self):
        _, preset, assets = parse_template(weather_template())
        path = self.root / 'front.png'
        path.write_bytes(assets['front.png'])
        layout = dict(preset['front'], bg_file=str(path))
        writer = HandWriter([str(ROOT / 'fonts/Aa偏偏你是我的期许.ttf')], layout, layout)
        before = writer.current_image.copy()
        writer.write_meta({'weather': '晴，25℃'})
        self.assertIsNotNone(ImageChops.difference(before, writer.current_image).getbbox())


class DynamicWebTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        _, self.preset, _ = parse_template(weather_template())
        self.config = {'paper_type': 'test_paper', 'paper_presets': {'test_paper': self.preset}}

    def test_dynamic_page_and_escaped_label(self):
        self.preset['fields'][0]['label'] = '<script>天气</script>'
        with patch('app._load_web_config', return_value=self.config):
            response = self.client.get('/')
        self.assertEqual(response.status_code, 200)
        self.assertIn('meta:test_paper:weather', response.text)
        self.assertIn('&lt;script&gt;天气&lt;/script&gt;', response.text)
        self.assertNotIn('<script>天气</script>', response.text)

    def test_generate_validates_before_render(self):
        headers = {'X-Requested-With': 'XMLHttpRequest'}
        with patch('app._load_web_config', return_value=self.config), patch('app.generate_images') as render:
            for value in ('', 'x' * 31):
                response = self.client.post('/generate', data={'paper_type': 'test_paper', 'content': '正文',
                                            'meta:test_paper:weather': value}, headers=headers)
                self.assertEqual(response.status_code, 422)
            render.assert_not_called()
            render.return_value = ([], 'test_paper', 'web_1234567890', None)
            response = self.client.post('/generate', data={'paper_type': 'test_paper', 'content': '正文',
                                        'meta:test_paper:weather': '晴', 'meta:other:weather': '雨'}, headers=headers)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(render.call_args.args[0], {'weather': '晴'})
            with self.client.session_transaction() as session:
                self.assertNotIn('meta:test_paper:weather', session.get('last_form_data', {}))


if __name__ == '__main__':
    unittest.main()
