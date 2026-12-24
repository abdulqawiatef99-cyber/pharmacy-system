"""Shared runner for sale-screen browser tests: serves the test app and runs a Playwright script in node."""
import json
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path


def run_node(case, script, *args, behind=None):
    """Runs `script` against case.app; returns the JSON object printed on its last line.
    `behind(flags_dir)` (optional) runs in a thread next to the browser, for changes made behind the screen."""
    import uvicorn
    # the server is given the port already held: let go and taken again, another test of the same machine had it in between. The protocol is
    # named, or asyncio leaves Nagle's delay on every answer (40 ms) and the pages of the tests are slower than the program's
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(case.app, host="127.0.0.1", port=port, log_level="error"))
    t = threading.Thread(target=server.run, args=([sock],), daemon=True)
    t.start()
    w = threading.Thread(target=behind, daemon=True) if behind else None
    if w:
        w.start()
    try:
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.05)
        r = subprocess.run([shutil.which("node"), "-e", script, f"http://127.0.0.1:{port}", *args],
                           capture_output=True, text=True, timeout=120, cwd=str(Path(__file__).parent))
    finally:
        server.should_exit = True
        t.join(10)
        sock.close()
        if w:
            w.join(10)
    case.assertEqual(r.returncode, 0, r.stderr[-2000:])
    return json.loads(r.stdout.strip().splitlines()[-1])


# Owner 20/12/2026: a one-piece (or service) line's quantity is a typed field on the line now; a packed line still
# shows its boxes and strips in a <b>. A test asks for the number the cashier sees, wherever the screen puts it.
# Review 20/12: on a typed field this is the text in the field, and that text may not be saved yet (a refused
# quantity, or a number the save has not taken). A test that means «the quantity the invoice will be saved with»
# must read the field's data-was (the quantity it was drawn from) or wait for the save; lineQty alone can pass on a
# number the server never took.
QTY = r"""
  const QTYFN = () => {
    window.lineQty = (row) => {
      const f = row && row.querySelector(".qty [data-qty]");
      if (f) return f.value;
      const b = row && row.querySelector(".qty b");
      return b ? b.innerText : "";
    };
  };
  await p.addInitScript(QTYFN);       // any reload of the page
  await p.evaluate(QTYFN);            // and the page that is already open
"""

LOGIN = r"""
  const b = await chromium.launch();
  const p = await b.newPage();
  await p.goto(base + '/');
  await p.waitForSelector('#loginForm');
  await p.evaluate(async ([u, w]) => fetch('/api/auth/login', { method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'pharm' }, body: JSON.stringify({ username: u, password: w }) }), [user, pw]);
"""
