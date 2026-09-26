const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require('node:path').join(__dirname, '../static/js/index.js'), 'utf8');
const start = source.indexOf('  function restoreDraft()');
const end = source.indexOf('  function getSelectedPaperInput()', start);

function restore(draft) {
  const field = {name: 'meta:p:meeting_date', type: 'date', tagName: 'INPUT', value: '2026-01-01'};
  const context = {
    generateForm: {querySelectorAll: () => [field]},
    pageData: {}, DRAFT_STORAGE_KEY: 'test', clearDraft() {},
    getSelectedPaperInput: () => ({value: 'p'}),
    window: {sessionStorage: {getItem: () => JSON.stringify(draft)}},
  };
  vm.runInNewContext(source.slice(start, end) + '\nrestoreDraft();', context);
  return field.value;
}

test('merge split template date draft and pad month/day', () => {
  assert.equal(restore({'meta:p:year': '2026', 'meta:p:month': '9', 'meta:p:day': '14'}), '2026-09-14');
});
test('existing unified date including explicit empty value takes priority', () => {
  assert.equal(restore({'meta:p:meeting_date': '', 'meta:p:year': '2026', 'meta:p:month': '9', 'meta:p:day': '14'}), '');
});
test('empty split date stays empty instead of falling back to today', () => {
  assert.equal(restore({'meta:p:year': '', 'meta:p:month': '', 'meta:p:day': ''}), '');
});
