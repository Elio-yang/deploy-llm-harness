// Diff.structuredPatch is from jsdiff 10.0.1. File content is always text.
(() => {
  'use strict';
  function compare(path, original, proposed) {
    if (original.length + proposed.length > 600000) return null;
    const patch = Diff.structuredPatch(path,path,original,proposed,'','',
      {context:3,timeout:180,maxEditLength:6000});
    if (!patch) return null;
    let added=0, removed=0;
    const hunks = patch.hunks.map(h => {
      let oldLine=h.oldStart, newLine=h.newStart;
      const lines = h.lines.map(raw => {
        const sign=raw[0];
        const prior = sign === ' ' || sign === '-' ? oldLine++ : null;
        const next = sign === ' ' || sign === '+' ? newLine++ : null;
        if (sign === '+') added++;
        if (sign === '-') removed++;
        return {sign,prior,next,text:raw.slice(1)};
      });
      return {label:'@@ -'+h.oldStart+','+h.oldLines+' +'+h.newStart+','+h.newLines+' @@',lines};
    });
    return {path,added,removed,hunks};
  }

  function render(element,patch) {
    element.replaceChildren();
    const make=(name,cls,text)=>{
      const node=document.createElement(name);
      node.className=cls;
      if (text!==undefined) node.textContent=text;
      return node;
    };
    const top=make('div','patch-meta');
    top.append(make('b','patch-file',patch.path),make('b','plus','+'+patch.added),make('b','minus','−'+patch.removed));
    element.append(top);
    if (!patch.hunks.length) element.append(make('p','','No text changes.'));
    for (const hunk of patch.hunks) {
      element.append(make('div','patch-loc',hunk.label));
      for (const line of hunk.lines) {
        const row=make('div','patch-row '+(line.sign==='+'?'insert':line.sign==='-'?'remove':'context'));
        row.append(make('span','',line.prior??''),make('span','',line.next??''),
          make('span','sign',line.sign),make('code','',line.text||' '));
        element.append(row);
      }
    }
  }
  window.WorkspaceDiff = Object.freeze({compare,render});
})();
