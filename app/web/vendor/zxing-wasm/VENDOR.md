# zxing-wasm (the barcode reader kept inside the program)

Vendored copy of the reading half of [zxing-wasm](https://github.com/Sec-ant/zxing-wasm) **3.1.9**, the
WebAssembly port of ZXing-C++. Licence: MIT, in `LICENSE` beside this file (copyright Ze-Zheng Wu).

The program uses it as the camera's barcode decoder when the browser has no `BarcodeDetector` that can read a
medicine box's DataMatrix (see `app/web/barcode-engine.js`). It is served from this program's own `/static` and
never from the internet, and it works offline.

| File | From the package |
| --- | --- |
| `share.js` | `dist/es/share.js` |
| `reader/index.js` | `dist/es/reader/index.js` (imports `../share.js`) |
| `reader/zxing_reader.wasm` | `dist/reader/zxing_reader.wasm` (the reader build, ~959 KB) |

Nothing in these files was edited. To update: `npm pack zxing-wasm`, unpack, copy the three files above and the
package `LICENSE`, then run `python -m unittest tests.test_barcode_engine` (it decodes a real DataMatrix through
the wasm, so a broken copy fails there instead of in the shop).

The writer half (`zxing_writer.wasm`) and the `full` build are not included: the program only reads codes.
