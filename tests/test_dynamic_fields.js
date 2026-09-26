const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require('node:path').join(__dirname, '../static/js/index.js'), 'utf8');

// 执行生产脚本中的独立函数，使用最小 DOM 替身验证切换及草稿行为。
function loadFunction(name, next, context) {
  const start = source.indexOf(`  function ${name}(`);
  const end = source.indexOf(next, start);
  assert.ok(start >= 0 && end > start);
  vm.runInNewContext(source.slice(start, end) + `\nthis.run = ${name};`, context);
  return context.run;
}

test('switching templates disables only inactive inputs and preserves values', () => {
  let selected = {value: 'meeting'};
  const groups = ['meeting', 'duty'].map(name => ({
    dataset: {templateFields: name}, hidden: false,
    inputs: [{name: `meta:${name}:weather`, value: name === 'meeting' ? '晴' : '雨', disabled: false}],
    querySelectorAll() { return this.inputs; },
  }));
  const sync = loadFunction('syncTemplateFields', '\n  if (generateForm)', {
    getSelectedPaperInput: () => selected,
    document: {querySelectorAll: () => groups},
  });
  sync();
  assert.equal(groups[0].inputs[0].disabled, false);
  assert.equal(groups[1].inputs[0].disabled, true);
  selected = {value: 'duty'};
  sync();
  assert.equal(groups[0].hidden, true);
  assert.equal(groups[1].hidden, false);
  assert.equal(groups[0].inputs[0].value, '晴');
  assert.equal(groups[1].inputs[0].value, '雨');
});

test('draft retains inactive template values but not unchecked template radios', () => {
  const fields = [
    {type: 'radio', name: 'paper_type', value: 'meeting', checked: false},
    {type: 'radio', name: 'paper_type', value: 'duty', checked: true},
    {name: 'meta:meeting:weather', value: '晴', disabled: true},
    {name: 'meta:duty:weather', value: '雨', disabled: false},
    {type: 'file', name: 'upload', value: 'private-path'},
  ];
  const collect = loadFunction('collectDraft', '\n  function persistDraft', {
    generateForm: {querySelectorAll: () => fields},
  });
  assert.deepEqual(JSON.parse(JSON.stringify(collect())), {
    paper_type: 'duty', 'meta:meeting:weather': '晴', 'meta:duty:weather': '雨',
  });
});
