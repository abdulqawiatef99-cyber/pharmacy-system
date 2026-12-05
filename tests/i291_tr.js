// #291: runs the strings the customers screen really renders through the app's own trString() with i18n-en.js.
// usage: node tests/i291_tr.js <repo>   prints JSON {input: english}
const fs = require("fs"), path = require("path"), vm = require("vm");
const repo = process.argv[2];
const js = fs.readFileSync(path.join(repo, "app/web/app.js"), "utf8");
const ctx = { window: {} }; vm.createContext(ctx);
vm.runInContext(fs.readFileSync(path.join(repo, "app/web/i18n-en.js"), "utf8"), ctx);
const code = js.slice(js.indexOf("const AR = /"), js.indexOf("const SKIP = new Set"));
const setup = js.slice(js.indexOf("    const dict = window.I18N_EN || {};"), js.indexOf("  I18N.on = true; h.lang"));
const prog = `const I18N = { on: true, map: null, re: null };\n${code}\nfunction init(window){\n${setup.replace(/^\s*}\s*$/m, "")}\n}\ninit(window);\nglobalThis.trString = trString;`;
const c2 = { window: { I18N_EN: ctx.window.I18N_EN } }; vm.createContext(c2); vm.runInContext(prog, c2);
const out = {};
for (const s of JSON.parse(process.argv[3])) out[s] = c2.trString(s);
console.log(JSON.stringify(out));
