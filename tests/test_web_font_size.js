const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require('node:path').join(__dirname, '../static/js/index.js'), 'utf8');
const start = source.indexOf('  function syncFontSize(');
const end = source.indexOf('  function getPaperPreviewItems()', start);

function sync(value, reset) {
  const fontSizeInput = {value, min: '40', max: '57'};
  const fontSizeHelp = {textContent: ''};
  const context = {
    fontSizeInput, fontSizeHelp,
    getSelectedPaperInput: () => ({dataset: {fontSizeDefault: '95', fontSizeMin: '76', fontSizeMax: '108'}}),
  };
  vm.runInNewContext(source.slice(start, end) + `\nsyncFontSize(${reset});`, context);
  return {fontSizeInput, fontSizeHelp};
}

test('on template switch set its own default and safe range', () => {
  const {fontSizeInput, fontSizeHelp} = sync('50', true);
  assert.deepEqual(fontSizeInput, {value: '95', min: '76', max: '108'});
  assert.match(fontSizeHelp.textContent, /默认 95 像素，可设置 76～108/);
});

test('on initial load retain submitted or saved size, fill missing value', () => {
  assert.equal(sync('102', false).fontSizeInput.value, '102');
  assert.equal(sync('', false).fontSizeInput.value, '95');
});

test('old draft switching templates without size uses the new template default', () => {
  const restoreStart = source.indexOf('  function restoreDraft()');
  for (const [draftSize, expected] of [[undefined, '110'], ['120', '120']]) {
    const paperTemplateInputs = [
      {name: 'paper_type', type: 'radio', value: 'default', checked: true},
      {name: 'paper_type', type: 'radio', value: 'single_sided_18lines', checked: false,
        dataset: {fontSizeDefault: '110', fontSizeMin: '88', fontSizeMax: '126'}},
    ];
    const fontSizeInput = {name: 'font_size', type: 'number', tagName: 'INPUT', value: '50'};
    const draft = {paper_type: 'single_sided_18lines'};
    if (draftSize !== undefined) draft.font_size = draftSize;
    const context = {
      generateForm: {querySelectorAll: (selector) => selector.includes('date') ? [] : [...paperTemplateInputs, fontSizeInput]},
      pageData: {}, DRAFT_STORAGE_KEY: 'test', clearDraft() {}, paperTemplateInputs, fontSizeInput,
      fontSizeHelp: {textContent: ''},
      window: {sessionStorage: {getItem: () => JSON.stringify(draft)}},
    };
    vm.runInNewContext(source.slice(restoreStart, end) + `
      const originalPaper = getSelectedPaperInput();
      const hasSavedFontSize = restoreDraft();
      syncFontSize(!hasSavedFontSize && originalPaper !== getSelectedPaperInput());
    `, context);
    assert.equal(fontSizeInput.value, expected);
    assert.equal(fontSizeInput.min, '88');
  }
});
