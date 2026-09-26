const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require('node:path').join(__dirname, '../static/js/template_editor.js'), 'utf8');
function editorSize(width = 210, height = 297) {
  const elements = Object.fromEntries(['paperWidth', 'paperHeight', 'paperSizePreset', 'paperSizeHint', 'swapPaperSize'].map(id => [id, {}]));
  elements.paperWidth.value = width; elements.paperHeight.value = height;
  const context = {$: id => elements[id], current: () => ({width: 595, height: 842}), changed() {}};
  vm.runInNewContext(source.slice(source.indexOf('  const paperSizes ='), source.indexOf('  function payload(')), context);
  return {elements, context};
}
test('paper size presets and landscape preserve exact mm', () => {
  const {elements, context} = editorSize();
  assert.equal(context.paperSize().width_mm, 210);
  elements.paperSizePreset.value = 'letter'; elements.paperSizePreset.onchange();
  assert.equal(context.paperSize().width_mm, 215.9);
  elements.swapPaperSize.onclick();
  assert.equal(context.paperSize().height_mm, 215.9);
  assert.equal(context.paperSize().width_mm, 279.4);
});
test('invalid dimensions rejected and aspect mismatch explained', () => {
  const {elements, context} = editorSize(210, 210);
  context.syncPaperSize();
  assert.match(elements.paperSizeHint.textContent, /留白/);
  elements.paperWidth.value = 'NaN';
  assert.throws(() => context.paperSize(), /50至1000/);
});
