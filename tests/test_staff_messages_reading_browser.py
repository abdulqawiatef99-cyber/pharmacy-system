"""A staff message is read when its LAST line was in front of the reader, in a real browser (Codex on 897, the
independent review of 915).

The page has an eye of its own (EYE): every 40 ms, and in every frame the program asks for, it notes which messages have their
last line really in front of the reader, whatever the program believes. What the writer is told was read is compared with it.
What must be read is waited for, however slow the machine is; what must stay unread is looked at after a pause. The ten-second refresh is made one
second by the page's own clock: nothing in the program is changed for it.
"""
from datetime import timedelta
from unittest import mock

from app.core import people, ui_settings
from app.core.clock import local_today
from app.staff import messages
from tests import test_shortage_book_reading_browser as book
from tests.helpers import needs_browser
from tests.test_api import APICase

PW = "Staff-Pass-2026"
LATER = local_today() + timedelta(days=40)          # the day of a task: one that has not come, whatever the day of the run

OPEN = book.HEAD + r"""
  await p.addInitScript(() => {
    window.__eye = JSON.parse(sessionStorage.eye || '{}');
    const every = window.setInterval, frame = window.requestAnimationFrame;
    window.__front = (known) => {
      if (document.hidden || window.__away) return [];
      const ids = [];
      for (const row of document.querySelectorAll('#stmList .sbk-msg')) {
        if (known[row.dataset.id]) continue;
        const words = document.createRange(); words.selectNodeContents(row.querySelector('.sbk-text'));
        const own = row.getBoundingClientRect();           // a message with nothing to draw is seen at its own foot
        const line = [...words.getClientRects()].filter((r) => r.width && r.height).pop() || new DOMRect(own.left, own.bottom - 10, own.width, 8);
        const v = window.visualViewport, y = line.top + line.height / 2;
        const at = y < v.offsetTop + v.height && document.elementFromPoint(line.left + line.width / 2, y);
        if (at && row.contains(at)) ids.push(row.dataset.id);
      }
      return ids;
    };
    const see = () => { for (const id of window.__front(window.__eye)) { window.__eye[id] = 1; sessionStorage.eye = JSON.stringify(window.__eye); } };
    every(see, 40);
    window.requestAnimationFrame = (f) => frame((t) => { see(); f(t); });
  });
  const errors = []; p.on('pageerror', (e) => errors.push(e.message));
  const talk = async () => { await p.goto(base + '/#/messages'); await p.reload(); await p.locator('.stm-person').first().click(); await p.waitForSelector('#stmForm'); };
  const waiting = () => p.evaluate(async () => (await (await fetch('/api/staff-messages/summary')).json()).unread);
  const inTheEnd = async (n) => { for (let i = 0; i < 100 && await waiting() !== n; i++) await p.waitForTimeout(100); return waiting(); };
  const upTo = (n) => p.waitForFunction((n) => document.querySelectorAll('#stmList .sbk-msg').length >= n, n, { timeout: 20000 });
  const pause = (ms) => p.waitForTimeout(ms);
  const toTop = () => p.evaluate(() => { document.querySelector('#stmList').scrollTop = 0; });
  const eye = () => p.evaluate(() => Object.keys(window.__eye));
  // 'hidden', or the arrow it carries, or that it is drawn where he cannot see it
  const drawn = () => p.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))));
  const button = async () => { await drawn(); return p.evaluate(() => { const b = document.querySelector('#stmNew'); if (b.hidden) return 'hidden';
    const r = b.getBoundingClientRect(), e = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    return e && b.contains(e) ? b.textContent.trim().slice(-1) : `off the screen, at ${Math.round(r.top)} of ${innerHeight}`; }); };
  const press = async () => { await p.locator('#stmNew').click({ timeout: 5000 }).catch(() => {}); await pause(250); };    // it may leave as he presses it
  const box = () => p.inputValue('#stmForm [name=text]');
  const texts = () => p.locator('#stmList .sbk-text').allInnerTexts();
  // the next refresh leaves, and its answer waits for answer(): it brings what was written in between
  const held = async () => { const url = '**/api/staff-messages?with=*'; let answer; const go = new Promise((done) => { answer = done; });
    await p.route(url, async (r) => { await go; await r.fallback().catch(() => {}); });
    return { asked: p.waitForRequest((r) => r.url().includes('/api/staff-messages?with=')), answer }; };
  const slow = (url, method, ms) => p.route(url, async (r) => { if (r.request().method() !== method) return r.fallback(); await new Promise((d) => setTimeout(d, ms)); await r.fallback().catch(() => {}); });
""" + f"""
  const LATER = '{LATER:%d/%m/%Y}';
"""

TAIL = r"""
  out.errors = errors; out.eye = await eye();
""" + book.TAIL

READING = OPEN + r"""
  // 60 wait and a page holds 50: it opens at the first of them, and only what is in front of him is read
  await talk(); await upTo(60); await pause(400);
  out.openedEye = await eye(); out.opened = [await inTheEnd(60 - out.openedEye.length), await button()];
  // straight to the end, over those between: they stay unread, and the button takes him back to the first of them
  await p.evaluate(() => { const l = document.querySelector('#stmList'); l.scrollTop = l.scrollHeight; }); await pause(1300);
  out.jumped = [await waiting(), await button()];
  await press();
  for (out.presses = 0; await button() !== 'hidden' && out.presses < 60; out.presses++) await press();
  await pause(300);
  out.through = [await inTheEnd(0), await button()];
  // up in the older ones, one arrives
  await toTop(); await pause(300); await behind('one'); await upTo(61); await pause(400);
  out.whileAbove = [await waiting(), await button()];
  await press(); await pause(300);
  out.after = [await inTheEnd(0), await button()];
  // at the end the next one is followed, and read
  await behind('two'); await upTo(62); await pause(500);
  out.atTheEnd = [await inTheEnd(0), await button()];
  // by his own hand, with the wheel and not with the button
  await toTop(); await pause(200); await behind('three'); await upTo(65); await pause(300);
  out.three = [await waiting(), await button()];
  await p.evaluate(() => { const l = document.querySelector('#stmList'); l.scrollTop = l.scrollHeight - l.clientHeight - 260; });
  for (let i = 0; i < 12; i++) { await p.evaluate(() => { document.querySelector('#stmList').scrollTop += 60; }); await drawn(); }
  out.byHand = [await inTheEnd(0), await button()];
  // the answer of a refresh that comes after he has gone to another screen reads nothing
  const late = await held(); await behind('four'); await late.asked;
  await p.evaluate(() => { location.hash = '#/items'; }); await p.waitForFunction(() => !document.querySelector('#stmList')); late.answer(); await pause(1500);
  out.left = await waiting();
""" + TAIL

LONG = OPEN + r"""
  const top = () => p.evaluate(() => [Math.round(document.querySelector('#stmList').scrollTop), Math.round(scrollY)]);
  await talk(); await upTo(5); await pause(500);
  out.opened = [await waiting(), await button()];                 // its first line is in front of him: not its last
  const at = await top();
  await behind('one'); await upTo(6); await pause(600);
  out.moved = JSON.stringify(at) !== JSON.stringify(await top());
  out.waiting = [await waiting(), await button()];
  const down = async () => { const tops = []; while (await button() === '↓' && tops.length < 30) { await press(); tops.push((await top())[0]); } await pause(300); return tops; };
  out.tops = await down();
  out.end = [await inTheEnd(0), await button()];
  // the last one is long and he has read it; he goes back up into it: the next one waits for him there too
  await behind('two'); await upTo(7); await pause(500); await down();
  await p.evaluate(() => { document.querySelector('#stmList').scrollTop -= 700; }); await pause(300);
  const back = await top();
  await behind('three'); await upTo(8); await pause(600);
  out.movedBack = JSON.stringify(back) !== JSON.stringify(await top());
  out.last = [await waiting(), await button()];
""" + TAIL

PHONES = OPEN + r"""
  out.at = {};
  for (const [w, h, foot] of [[360, 640], [360, 800], [390, 844], [393, 852], [412, 915], [1366, 768], [390, 664, 'foot'], [390, 845]]) {
    if (foot) await behind(foot);                           // from here on the program's bar is at the foot of the screen
    await p.setViewportSize({ width: w, height: h }); await talk(); await upTo(20); await pause(300);
    await toTop(); await pause(200);
    const n = await p.locator('#stmList .sbk-msg').count();
    await behind(`w${w}h${h}`); await upTo(n + 1); await pause(300);
    const waits = [await waiting(), await button()];
    await press(); await pause(300);
    out.at[`${w}x${h}`] = [waits, [await inTheEnd(0), await button()]];
  }
""" + TAIL

COVERED = OPEN + r"""
  await talk(); await upTo(3); await pause(400);
  const cover = (on) => p.evaluate((on) => { document.querySelector('#cover')?.remove(); if (!on) return;
    const d = document.createElement('dialog'); d.id = 'cover'; d.style = 'inset:0;width:100vw;height:100vh;max-width:none;max-height:none'; document.body.append(d); d.showModal(); }, on);
  await cover(true); await behind('one'); await upTo(4); await pause(1300);
  out.covered = await waiting();
  await cover(false); await pause(1300);
  out.uncovered = [await waiting(), await button()];
  if (await button() !== 'hidden') await press();
  // a tab he is not looking at
  const away = (on) => p.evaluate((on) => { window.__away = on; Object.defineProperty(document, 'hidden', { configurable: true, get: () => on }); }, on);
  await toTop(); await p.evaluate(() => { const l = document.querySelector('#stmList'); l.scrollTop = l.scrollHeight; }); await pause(300);
  // the answer of a refresh that left before he turned to another tab
  const late = await held(); await behind('two'); await late.asked;
  await away(true); late.answer(); await upTo(5); await pause(900);
  out.hidden = await waiting();
  await p.unroute('**/api/staff-messages?with=*');
  await away(false); await p.evaluate(() => document.dispatchEvent(new Event('visibilitychange'))); await pause(1500);
  if (await button() !== 'hidden') await press();
  out.back = await inTheEnd(0);
  // a phone's keyboard, or two fingers on the page: he sees less of it than there is
  const sees = (part) => p.evaluate((part) => { const real = (window.__real ||= window.visualViewport), h = document.querySelector('#stmList').getBoundingClientRect().top + 40;
    Object.defineProperty(window, 'visualViewport', { configurable: true, get: () => (part ? { offsetLeft: 0, offsetTop: 0, width: innerWidth, height: h } : real) }); }, part);
  await sees(true); await behind('three'); await upTo(6); await pause(1300);
  out.keyboard = await waiting();
  await sees(false); await pause(1300);
  if (await button() !== 'hidden') await press();
  out.open = await inTheEnd(0);
""" + TAIL

SLOW_READ = OPEN + r"""
  let late = 6000;                                          // the first «read» is very late, and the next ones late
  await p.route('**/seen', async (r) => { const ms = late; late = 1500; await new Promise((d) => setTimeout(d, ms)); await r.fallback().catch(() => {}); });
  // what he writes at once is sent: the form does not wait for «read»
  await talk();
  await p.fill('#stmForm [name=text]', 'رد سريع'); await p.click('#stmForm [type=submit]');
  await p.waitForSelector('#stmList .sbk-msg.own', { timeout: 4500 });
  out.address = p.url().split('/').slice(3, 6).join('/');
  // he goes down through the eight faster than «read» is answered, and no refresh comes: nothing he saw is left behind
  await p.route('**/api/staff-messages?with=*', (r) => r.abort());
  await toTop();
  for (let i = 0; i < 18; i++) { await drawn(); await p.evaluate(() => { document.querySelector('#stmList').scrollTop += 50; }); }
  await drawn(); out.seen = (await eye()).length;
  out.read = await inTheEnd(0);
""" + TAIL

BURST = OPEN + r"""
  // he is at the end, and more than a page arrives in one refresh: the first of them stands in front of him, with no hole
  await talk(); await upTo(5); await pause(300);
  await behind('one'); await upTo(65); await pause(500);
  out.waits = [await waiting(), await button(), await p.locator('#stmOlder').isVisible()];
  out.first = await p.evaluate(() => { const box = document.querySelector('#stmList').getBoundingClientRect();
    return [...document.querySelectorAll('#stmList .sbk-msg')].find((r) => r.getBoundingClientRect().bottom > box.top + 20).querySelector('.sbk-text').textContent; });
""" + TAIL

ABOVE = OPEN + r"""
  await talk(); await upTo(20); await pause(300);
  await toTop(); await pause(200); await behind('one'); await upTo(21); await pause(300);
  await p.fill('#stmForm [name=text]', Array.from({ length: 14 }, (_, i) => `سطر ${i}`).join('\n')); await p.click('#stmForm [type=submit]');
  await upTo(22); await pause(500);
  out.sent = [await waiting(), await button()];
  out.clear = await p.evaluate(() => document.querySelector('#stmList').lastElementChild.getBoundingClientRect().bottom <= document.querySelector('#stmNew').getBoundingClientRect().top);
  await press(); await pause(300);
  out.pressed = [await inTheEnd(0), await button()];
""" + TAIL

TYPING = OPEN + r"""
  await talk(); await upTo(1);
  out.posts = 0; p.on('request', (r) => { if (r.method() === 'POST' && r.url().endsWith('/api/staff-messages')) out.posts++; });
  await slow('**/api/staff-messages', 'POST', 300);
  await p.locator('#stmForm [name=text]').click();
  for (const w of ['واحد', 'اتنين', 'تلاتة', 'اربعة']) { await p.keyboard.type(w, { delay: 60 }); await p.keyboard.press('Enter'); }
  await p.keyboard.type('لسه بيتكتب', { delay: 20 });
  await upTo(5); await pause(700);
  out.kept = await box(); out.sent = (await texts()).slice(1);
  // a task for a day, in answer to a message: the next words are neither
  await p.fill('#stmForm [name=text]', ''); await p.locator('#stmList [data-stm-reply]').first().click();
  await p.check('#stmForm [name=task]'); await p.fill('#stmForm [name=due]', LATER);
  await p.locator('#stmForm [name=text]').click(); await p.keyboard.type('هات الطلبية'); await p.keyboard.press('Enter');
  await p.keyboard.type('وشكرا', { delay: 40 }); await p.keyboard.press('Enter');
  await upTo(7); await pause(500);
  out.form = await p.evaluate(() => { const f = document.querySelector('#stmForm'); return [f.text.value, f.task.checked, f.due.value, document.querySelector('#stmReply').hidden]; });
""" + TAIL

UNSENT = OPEN + r"""
  await talk(); await upTo(1);
  const form = () => p.evaluate(() => { const f = document.querySelector('#stmForm'); return [f.text.value, f.task.checked, f.due.value, !document.querySelector('#stmReply').hidden]; });
  const note = () => p.locator('#stmUnsent').isVisible();
  let cut = true;
  // the first is saved and its answer is lost; the network is down for everything after it
  await p.route('**/api/staff-messages', async (r) => { if (r.request().method() !== 'POST' || !cut) return r.fallback(); await r.fetch().catch(() => null); await r.abort(); });
  await p.locator('#stmList [data-stm-reply]').first().click(); await p.check('#stmForm [name=task]'); await p.fill('#stmForm [name=due]', LATER);
  await p.fill('#stmForm [name=text]', 'مهمة'); await p.click('#stmForm [type=submit]');
  await p.waitForSelector('#stmUnsent:not([hidden])', { timeout: 20000 });
  out.back = [await form(), (await p.locator('#stmUnsent').innerText()).includes('(1) «مهمة»')];
  // he presses «ردّ» on a message and then sends what waits: it goes as he wrote it, and the reply stays for his next words
  await p.locator('#stmList [data-stm-reply]').first().click();
  cut = false; await p.click('#stmForm [type=submit]'); await p.waitForFunction(() => document.querySelector('#stmUnsent').hidden); await pause(700);
  out.again = [await form(), await note()]; await p.click('#stmReply button');
  // two in a row: the second was being written, so the first waits above the box with its own button
  cut = true; await p.fill('#stmForm [name=text]', 'الأولى'); await p.click('#stmForm [type=submit]'); await p.fill('#stmForm [name=text]', 'التانية');
  await p.waitForSelector('#stmUnsent button:not([hidden])', { timeout: 20000 });
  out.waits = [await box(), (await p.locator('#stmUnsent').innerText()).includes('الأولى')];
  cut = false; await p.click('#stmForm [type=submit]'); await p.waitForFunction(() => document.querySelector('#stmUnsent').hidden); await pause(900);
  out.done = [await box(), await note()];
  // the program failed after saving it: that is not a refusal, and it goes again with its own key
  let fail = true;
  await p.route('**/api/staff-messages', async (r) => { if (r.request().method() !== 'POST' || !fail) return r.fallback(); await r.fetch().catch(() => null); await r.fulfill({ status: 500, contentType: 'application/json', body: '{"error":{"code":"internal","message":"حدث خطأ"}}' }); });
  await p.fill('#stmForm [name=text]', 'اتحفظت'); await p.click('#stmForm [type=submit]'); await p.waitForSelector('#stmUnsent button:not([hidden])');
  fail = false; await p.click('#stmUnsent button'); await p.waitForFunction(() => document.querySelector('#stmUnsent').hidden);
  // a task for a day that has passed is refused; corrected, it goes before what he wrote after it
  await slow('**/api/staff-messages', 'POST', 500);
  await p.check('#stmForm [name=task]'); await p.fill('#stmForm [name=due]', '01/02/2026'); await p.fill('#stmForm [name=text]', 'مهمة بيوم'); await p.click('#stmForm [type=submit]');
  await p.fill('#stmForm [name=text]', 'بعد المهمة'); await p.press('#stmForm [name=text]', 'Enter'); await p.waitForSelector('#stmUnsent button:not([hidden])');
  out.corrected = [await form(), (await p.locator('#stmUnsent').innerText()).includes('(1) «بعد المهمة»')];
  await p.fill('#stmForm [name=due]', LATER); await p.press('#stmForm [name=text]', 'Enter'); await upTo(7); await pause(300);
  // refused by the program: it was not saved, and it comes back to him before the words he is writing, a task of their own
  await behind('gone');
  await p.fill('#stmForm [name=text]', 'لحساب موقوف'); await p.click('#stmForm [type=submit]'); await p.check('#stmForm [name=task]'); await p.fill('#stmForm [name=due]', LATER); await p.fill('#stmForm [name=text]', 'وبعدها');
  await p.waitForSelector('#stmUnsent:not([hidden])'); await pause(300);
  out.refused = [...await form(), await p.locator('#stmUnsent button').isVisible()];
""" + TAIL

QUEUE = OPEN + r"""
  await talk(); await upTo(1);
  const waits = '#stmUnsent:not([hidden]) button:not([hidden])';
  const send = async (text) => { await p.fill('#stmForm [name=text]', text); await p.press('#stmForm [name=text]', 'Enter'); };
  const allGone = () => p.waitForFunction(() => document.querySelector('#stmUnsent').hidden && document.querySelector('#stmSending').hidden && !document.querySelector('#stmForm').text.value);
  // the program fails before it saves, and keeps the key it was given: one press sends it, and what he writes after it goes too
  await behind('breaks'); await send('وقعت'); await p.waitForSelector(waits); await behind('mended');
  await p.click('#stmUnsent button'); await upTo(2); await send('وبعدها'); await upTo(3); await allGone();
  // it fails after it has saved: the conversation holds it, so it is not written again
  await behind('breaksLate'); await send('اتحفظت'); await p.waitForSelector(waits); await behind('mendedToo');
  await p.click('#stmUnsent button'); await allGone(); await upTo(4);
  // refused, corrected and sent while the one after it is on its way: neither is lost
  await slow('**/api/staff-messages', 'POST', 900);
  await p.check('#stmForm [name=task]'); await p.fill('#stmForm [name=due]', '01/02/2026'); await send('ليوم فات'); await send('التانية');
  await p.waitForSelector(waits); await p.click('#stmUnsent button');
  await p.fill('#stmForm [name=due]', LATER); await p.press('#stmForm [name=text]', 'Enter');
  await upTo(6); await allGone();
  // the same words twice, and the program fails at the second: the first is not taken for it
  await send('تمام'); await send('تمام'); await upTo(7); await behind('breaksAgain'); await p.waitForSelector(waits); await behind('mendedAgain');
  await p.click('#stmUnsent button'); await upTo(8); await allGone(); out.texts = await texts();
  // his sign-in ends while he writes: he is told once he is back, and it waits for him
  await p.unroute('**/api/staff-messages'); const reading = '**/api/staff-messages?with=*';
  await p.route(reading, (r) => r.abort()); await behind('ended'); await send('بعد الدخول'); await p.waitForSelector('#loginForm'); await p.unroute(reading);
  await p.fill('#loginForm [name=username]', user); await p.fill('#loginForm [name=password]', pw); await p.click('#loginForm [type=submit]');
  out.told = await p.waitForFunction(() => document.querySelector('#toast').innerText.includes('لم تُرسل (1)'), null, { timeout: 8000 }).then(() => true, () => false);
  const again = async () => { await p.evaluate(() => { location.hash = '#/items'; }); await p.waitForFunction(() => !document.querySelector('#stm'));
    await p.evaluate(() => { location.hash = '#/messages'; }); await p.locator('.stm-person').first().click(); await p.waitForSelector('#stmList'); };
  await again(); out.waits = await p.locator('#stmUnsent').innerText(); await p.click('#stmUnsent button'); await upTo(9); await allGone();
  // the colleague's account is stopped while a message waits: it is shown to him once, and he is no longer asked about it
  await p.route('**/api/staff-messages', (r) => (r.request().method() === 'POST' ? r.abort() : r.fallback()));
  await send('لن تصل'); await p.waitForSelector(waits, { timeout: 20000 }); await behind('stopped');
  const asked = () => p.evaluate(() => { const e = new Event('beforeunload', { cancelable: true }); window.dispatchEvent(e); return e.defaultPrevented; });
  out.asked = [await asked()]; await again(); out.never = await p.locator('.stm .sbk-unsent').innerText(); out.asked.push(await asked(), await p.locator('#stmForm').count());
""" + TAIL

TWINS = OPEN + r"""
  await talk(); await upTo(1); await behind('breaks');
  await p.check('#stmForm [name=task]'); await p.fill('#stmForm [name=due]', 'DAY'); await p.fill('#stmForm [name=text]', 'هات الطلبية');
  await p.press('#stmForm [name=text]', 'Enter'); await p.waitForSelector('#stmUnsent:not([hidden]) button:not([hidden])');
  await behind('twins'); await p.click('#stmUnsent button');
  await p.waitForFunction(() => document.querySelector('#stmUnsent').hidden && document.querySelector('#stmSending').hidden); await upTo(4);
""" + TAIL

AS_TYPED = OPEN + r"""
  await talk(); await upTo(5); await pause(600);
  for (let i = 0; i < 5 && await button() !== 'hidden'; i++) await press();
  out.texts = await texts(); out.waits = [await inTheEnd(0), await button()];
  await p.evaluate(() => { location.hash = '#/messages'; }); await p.waitForSelector('#stmTasks li');
  out.task = await p.locator('#stmTasks .sbk-text').first().innerText();
  out.title = await p.locator('#stm h1').innerText();
  // the words of others and his own, beside the program's: in the reply bar, and in the note over what was not sent
  await p.locator('.stm-person').first().click(); await upTo(5);
  await p.locator('#stmList .sbk-msg', { hasText: 'العملاء' }).locator('[data-stm-reply]').click(); out.reply = await p.locator('#stmReply span').innerText();
  await p.route('**/api/staff-messages', (r) => (r.request().method() === 'POST' ? r.abort() : r.fallback()));
  await p.fill('#stmForm [name=text]', 'هات 3 علبة'); await p.press('#stmForm [name=text]', 'Enter');
  await p.waitForSelector('#stmUnsent:not([hidden])', { timeout: 20000 }); out.note = await p.locator('#stmUnsent span').innerText();
""" + TAIL

WRITING = OPEN + r"""
  out.at = {}; let bars; const stays = new Set(), look = async () => { for (const id of await p.evaluate(() => window.__front({}))) stays.add(id);
    bars.add(await p.evaluate(() => document.querySelector('#topbar').getBoundingClientRect().height)); };
  for (const [w, h, bar] of [[360, 640, 'top'], [390, 664, 'top'], [360, 740, 'top'], [1366, 768, 'top'], [390, 844, 'bottom'], [1200, 560, 'right']]) {
    await p.setViewportSize({ width: w, height: h });
    await behind(`${bar}${w}h${h}`); await talk(); await upTo(20); await pause(400);
    const n = await p.locator('#stmList .sbk-msg').count(), place = () => p.evaluate(() => document.querySelector('#stmForm [name=text]').getBoundingClientRect().top);
    await p.locator('#stmForm [name=text]').click(); await p.keyboard.type('بكتب');
    await p.evaluate(() => document.querySelector('#stmForm [type=submit]').scrollIntoView({ block: 'nearest' })); await pause(200);
    const at = await place();
    await behind(`w${w}h${h}${bar}`); await upTo(n + 6); await pause(500);
    const still = Math.abs(await place() - at) < 3; bars = new Set(); await look();
    // pressed as Safari presses a button: his box does not lose the keyboard by itself
    for (let i = 0; i < 6 && await button() !== 'hidden'; i++) { await p.evaluate(() => document.querySelector('#stmNew').click()); await pause(250); await look(); }
    await pause(300);
    out.at[`${w}x${h} ${bar}`] = [await p.evaluate(() => document.body.dataset.topbar), still, await inTheEnd(0), await box(), await look() || bars.size];
  }
  out.stays = [...stays];
""" + TAIL

AWAY = OPEN + r"""
  await talk(); await upTo(1);
  const send = async (t) => { await p.fill('#stmForm [name=text]', t); await p.press('#stmForm [name=text]', 'Enter'); };
  const note = () => p.evaluate(() => { const n = document.querySelector('#stmUnsent'); return n.hidden ? '' : n.querySelector('span').textContent; });
  const talkTo = await p.evaluate(() => location.hash);
  const back = async () => { await p.evaluate((h) => { location.hash = h; }, talkTo); await p.waitForSelector('#stmForm'); await pause(300); };
  const asked = []; p.on('dialog', (d) => { asked.push(d.type() + ' ' + d.message()); d.accept(); });
  let cut = true;
  await p.route('**/api/staff-messages', (r) => (cut && r.request().method() === 'POST' ? r.abort() : r.fallback()));
  // three on a dead network, and he goes to another screen: he is told, and they wait for him there
  await send('الأولى'); await send('التانية'); await send('التالتة');
  await p.evaluate(() => { location.hash = '#/items'; });
  await p.waitForFunction(() => document.querySelector('#toast').textContent.includes('Mona'), null, { timeout: 20000 });
  out.told = (await p.locator('#toast').innerText()).trim();
  // a new version comes while he is on the home page: the page loads itself again only when nothing waits in it
  await p.evaluate(() => { location.hash = '#/home'; window.__same = true; });
  await p.route('**/api/health', async (r) => { const a = await r.fetch(); await r.fulfill({ response: a, json: { ...await a.json(), web: 'newer' } }); });
  await pause(3500); await p.evaluate(() => window.dispatchEvent(new Event('focus'))); await pause(800);
  out.same = await p.evaluate(() => window.__same === true);
  await back(); out.waits = await note();
  cut = false; await send('الرابعة'); await upTo(5); await pause(500);
  out.order = (await texts()).slice(1); out.noteAfter = await note();
  // three to Mona, the first one's answer slow, and one to Amal that finds no network; he signs out, and a colleague signs in on the
  // same PC as the network comes back: the first was his, and nothing else leaves in another name
  const sign = async (user, pw) => { await p.waitForSelector('#loginForm'); await p.fill('#loginForm [name=username]', user); await p.fill('#loginForm [name=password]', pw); await p.press('#loginForm [name=password]', 'Enter'); await p.waitForFunction(() => !document.querySelector('#loginForm')); };
  await p.route('**/api/staff-messages', async (r) => { if (r.request().method() !== 'POST' || !(r.request().postData() || '').includes('سر 1')) return r.fallback();
    const a = await r.fetch(); await pause(2500); await r.fulfill({ response: a }).catch(() => {}); });
  await send('سر 1'); await send('سر 2'); await send('سر 3');
  const amal = await p.evaluate(async () => '#/messages/' + (await (await fetch('/api/staff-messages/people')).json()).people.find((x) => x.name === 'Amal').id);
  await p.evaluate((h) => { location.hash = h; }, amal); await p.waitForFunction(() => document.querySelector('#stmTalk h2')?.textContent === 'Amal'); await p.waitForSelector('#stmForm');
  cut = true; await send('لأمل'); await pause(50);
  await p.click('#logout'); await p.waitForSelector('#loginForm'); out.asked = asked.splice(0);
  await sign('sara', """ + f"'{PW}'" + r"""); cut = false; await pause(4000);
  await back(); out.colleague = await note();
  await p.click('#logout'); await p.waitForSelector('#loginForm'); out.colleagueAsked = asked.splice(0).filter((q) => q.includes('رسايل'));
  await sign(user, pw); await p.evaluate((h) => { location.hash = h; }, amal); await p.waitForSelector('#stmUnsent button:not([hidden])'); out.hisToAmal = await note();
  await p.click('#stmUnsent button'); await upTo(1);
  await back(); await p.waitForFunction(() => document.querySelector('#stmTalk h2')?.textContent === 'Mona'); await pause(300); out.his = await note();
  await p.click('#stmUnsent button'); await upTo(8);
  // and before the page itself is closed or loaded again
  cut = true; await send('أخيرة'); await p.waitForSelector('#stmUnsent button:not([hidden])', { timeout: 20000 });
  await p.reload(); await pause(300); out.reload = asked.map((q) => q.split(' ')[0]);
""" + TAIL

PAGES = OPEN + r"""
  let reads = 0; p.on('request', (r) => { if (r.url().includes('/api/staff-messages?with=')) reads++; });
  await p.goto(base + '/#/messages'); await p.reload(); await p.waitForSelector('.stm-person');
  const count = async (name) => { reads = 0; await p.evaluate((name) => { location.hash = [...document.querySelectorAll('.stm-person')].find((a) => a.textContent.includes(name)).getAttribute('href'); }, name);
    await p.waitForSelector('#stmForm'); const n = reads; await pause(300);
    const first = await p.evaluate(() => { const box = document.querySelector('#stmList').getBoundingClientRect(); return [...document.querySelectorAll('#stmList .sbk-msg')].find((r) => r.getBoundingClientRect().bottom > box.top + 20).querySelector('.sbk-text').textContent; });
    await p.evaluate(() => { location.hash = '#/messages'; }); await p.waitForSelector('.stm-person'); return [n, first]; };
  out.mostlyHis = await count('Mona'); out.manyUnread = await count('Sara');
""" + TAIL


@needs_browser
class TestReadingAMessage(APICase):
    run_steps = book.TestReadingTheBook.run_steps

    def setUp(self):
        super().setUp()
        people.add_user(self.db, self.ctx, username="mona", full_name="Mona", password=PW, role_code="assistant")
        self.mona = self.login("mona", PW)
        self.flags = self.tmp / "flags"
        self.flags.mkdir()

    def write(self, *texts):
        return [messages.post(self.db, self.mona, self.ctx.user_id, t)["id"] for t in texts]

    def many(self, n, word="رسالة"):
        with self.db.transaction():      # they arrive together: a refresh that falls between two of them follows to the later ones
            return self.write(*(f"{word} {i}" for i in range(n)))

    def read_long_ago(self, n):
        ids = self.many(n, "قديمة")
        messages.seen(self.db, self.ctx, ids[-1])
        return set(ids)

    def called_read(self):
        return {r["id"] for r in self.db.all("SELECT id FROM staff_messages WHERE to_user=? AND seen_at IS NOT NULL",
                                             (self.ctx.user_id,))}

    def steps(self, script, width=1366, before=(), **steps):
        """Runs it, and holds it to the one rule: the writer is never told a message was read that was not in front of him."""
        out = self.run_steps(script, width, **steps)
        self.assertEqual(out["errors"], [], out)
        self.assertEqual(self.called_read() - set(before) - set(out["eye"]), set(), "called read, and its last line was never in front of him")
        return out

    def reading(self, width):
        ids = self.many(60)
        out = self.steps(READING, width, one=lambda: self.write("واحدة"), two=lambda: self.write("تانية"),
                         three=lambda: self.many(3, "تالتة"), four=lambda: self.write("رابعة"))
        seen = [i for i in ids if i in out["openedEye"]]
        self.assertTrue(0 < len(seen) < 20, out)
        self.assertEqual(seen, ids[:len(seen)], "it did not open at the first unread one")
        self.assertEqual(out["opened"], [60 - len(seen), "↓"], out)
        self.assertEqual(out["jumped"], [60 - len(seen), "↑"], "read with the ones he jumped over")
        self.assertGreater(out["presses"], 3, out)
        self.assertEqual(out["through"], [0, "hidden"], out)
        self.assertEqual(out["whileAbove"], [1, "↓"], "read before he saw it")
        self.assertEqual(out["after"], [0, "hidden"], out)
        self.assertEqual(out["atTheEnd"], [0, "hidden"], out)
        self.assertEqual(out["three"], [3, "↓"], out)
        self.assertEqual(out["byHand"], [0, "hidden"], out)
        self.assertEqual(out["left"], 1, "read after he had left the conversation")

    def test_on_the_counter(self):
        self.reading(1366)

    def test_on_a_phone(self):
        self.reading(390)

    def test_a_long_message_is_read_at_its_last_line_and_the_next_one_does_not_take_it_from_him(self):
        long = "\n".join(f"سطر {n}" for n in range(60))
        for width in (390, 1366):
            with self.subTest(width=width):
                self.tearDown()
                self.setUp()
                before = self.read_long_ago(4)
                self.write(long)
                out = self.steps(LONG, width, before, one=lambda: self.write("بعدها"), two=lambda: self.write(long),
                                 three=lambda: self.write("وبعدها"))
                self.assertEqual(out["opened"], [1, "↓"], "read at its first line")
                self.assertFalse(out["moved"], "the screen moved while he was reading")
                self.assertEqual(out["waiting"], [2, "↓"], out)
                self.assertEqual(out["tops"], sorted(out["tops"]), "the button took him back to its first line")
                self.assertEqual(out["end"], [0, "hidden"], out)
                self.assertFalse(out["movedBack"], "the screen moved while he was reading it again")
                self.assertEqual(out["last"], [1, "↓"], out)

    def test_the_button_is_on_the_screen_of_every_phone(self):
        sizes = ((360, 640), (360, 800), (390, 844), (393, 852), (412, 915), (1366, 768), (390, 664), (390, 845))
        before = self.read_long_ago(20)
        steps = {f"w{w}h{h}": lambda: self.write("جديدة") for w, h in sizes}
        last = {k: steps.pop(k) for k in ("w390h664", "w390h845")}
        out = self.steps(PHONES, 390, before, **steps, foot=lambda: ui_settings.save(self.db, self.ctx, {"topbar": "bottom"}), **last)
        self.assertEqual(out["at"], {f"{w}x{h}": [[1, "↓"], [0, "hidden"]] for w, h in sizes})

    def test_behind_a_window_or_a_hidden_tab_nothing_is_read(self):
        before = self.read_long_ago(3)
        out = self.steps(COVERED, 1366, before, one=lambda: self.write("واحدة"), two=lambda: self.write("تانية"), three=lambda: self.write("تالتة"))
        self.assertEqual(out["covered"], 1, "read behind a window that covers the conversation")
        self.assertEqual(out["hidden"], 1, "read in a tab he was not looking at")
        self.assertEqual(out["keyboard"], 1, "read under a phone's keyboard")
        self.assertEqual((out["back"], out["open"]), (0, 0), out)

    def test_a_slow_answer_to_read_neither_loses_what_he_saw_nor_what_he_writes(self):
        self.many(8)
        out = self.steps(SLOW_READ)
        self.assertEqual(out["address"], "#/messages/" + self.mona.user_id, "the page was loaded again, with his words in its address")
        self.assertEqual([r["body"] for r in self.db.all("SELECT body FROM staff_messages WHERE from_user=?", (self.ctx.user_id,))], ["رد سريع"])
        self.assertGreaterEqual(out["seen"], 8, out)
        self.assertEqual(out["read"], 0, "seen while another «read» was on its way, and left unread")

    def test_more_than_a_page_that_arrives_at_once_is_read_from_its_first(self):
        before = self.read_long_ago(5)
        out = self.steps(BURST, 1366, before, one=lambda: self.many(60, "كتير"))
        self.assertEqual(out["first"], "كتير 0")
        self.assertTrue(50 < out["waits"][0] < 60, out)
        self.assertEqual(out["waits"][1:], ["↓", False], out)

    def test_an_unread_one_above_him_is_reached_by_the_same_button(self):
        before = self.read_long_ago(20)
        out = self.steps(ABOVE, 1366, before, one=lambda: self.write("واحدة"))
        self.assertEqual(out["sent"], [1, "↑"], out)
        self.assertTrue(out["clear"], "the button lies on the last message")
        self.assertEqual(out["pressed"], [0, "hidden"], out)

    def test_every_message_goes_alone_however_slow_the_answer_is(self):
        first, = self.write("سؤال")
        out = self.steps(TYPING)
        self.assertEqual(out["sent"], ["واحد", "اتنين", "تلاتة", "اربعة"])
        self.assertEqual(out["kept"], "لسه بيتكتب")
        rows = self.db.all("SELECT kind, body, due_date, reply_to_id FROM staff_messages WHERE from_user=? ORDER BY rowid", (self.ctx.user_id,))
        self.assertEqual([tuple(r) for r in rows][4:], [("task", "هات الطلبية", LATER.isoformat(), first), ("message", "وشكرا", None, None)])
        self.assertEqual(out["form"], ["", False, "", True])
        self.assertEqual(out["posts"], 6, "one of them left twice")

    def test_what_could_not_be_sent_waits_and_is_written_once(self):
        first, = self.write("سؤال")
        out = self.steps(UNSENT, gone=lambda: people.set_active(self.db, self.ctx, self.mona.user_id, False))
        self.assertEqual(out["back"], [["", False, "", False], True], "the note does not say what waits, or the box is not free")
        self.assertEqual(out["again"], [["", False, "", True], False], "the reply of his next message left with the one that waited")
        self.assertEqual(out["waits"], ["التانية", True])
        self.assertEqual(out["done"], ["", False])
        self.assertEqual(out["corrected"], [["مهمة بيوم", True, "01/02/2026", False], True], out)
        self.assertEqual(out["refused"], ["لحساب موقوف\nوبعدها", True, f"{LATER:%d/%m/%Y}", False, False], out)
        rows = self.db.all("SELECT kind, body, reply_to_id FROM staff_messages WHERE from_user=? ORDER BY rowid", (self.ctx.user_id,))
        self.assertEqual([tuple(r) for r in rows], [("task", "مهمة", first), ("message", "الأولى", None), ("message", "التانية", None), ("message", "اتحفظت", None),
                                                    ("task", "مهمة بيوم", None), ("message", "بعد المهمة", None)])

    def test_a_message_that_waits_is_never_lost_nor_blocks_the_next_ones(self):
        first, = self.write("سؤال")
        self.addCleanup(mock.patch.stopall)

        def fails(name):                                   # a real failure inside the program: before the message is saved, or after
            broken = mock.patch.object(messages, name, side_effect=RuntimeError("synthetic failure"))
            broken.start()
            return broken

        def ended():
            with self.db.transaction():
                self.db.execute("UPDATE sessions SET revoked_at='2026-12-22T00:00:00.000Z' WHERE user_id=?", (self.ctx.user_id,))

        held = []
        out = self.steps(
            QUEUE, 1366, [first], breaks=lambda: held.append(fails("new_id")), mended=lambda: held.pop().stop(),
            breaksLate=lambda: held.append(fails("_shape")), mendedToo=lambda: held.pop().stop(),
            breaksAgain=lambda: held.append(fails("new_id")), mendedAgain=lambda: held.pop().stop(), ended=ended,
            stopped=lambda: people.set_active(self.db, self.ctx, self.mona.user_id, False))
        self.assertEqual(out["texts"], ["سؤال", "وقعت", "وبعدها", "اتحفظت", "التانية", "ليوم فات", "تمام", "تمام"])
        self.assertTrue(out["told"], "nobody told him that his message was not sent")
        self.assertIn("(1) «بعد الدخول»", out["waits"])
        self.assertIn("«لن تصل»", out["never"])
        self.assertEqual(out["asked"], [True, False, 0], "asked about a message he can neither send nor drop")
        rows = self.db.all("SELECT kind, body, due_date FROM staff_messages WHERE from_user=? ORDER BY rowid", (self.ctx.user_id,))
        self.assertEqual([tuple(r) for r in rows], [("message", "وقعت", None), ("message", "وبعدها", None), ("message", "اتحفظت", None),
                                                    ("message", "التانية", None), ("task", "ليوم فات", LATER.isoformat()), ("message", "تمام", None), ("message", "تمام", None),
                                                    ("message", "بعد الدخول", None)])

    def test_his_task_is_not_taken_for_another_message_of_the_same_words(self):
        """The second reviewer of 915: the program failed at a task before it was saved, and from another device he had written
        the same words. The look took that one for his task: it was gone with its day, and nobody told him."""
        first, = self.write("سؤال")
        broken = mock.patch.object(messages, "new_id", side_effect=RuntimeError("synthetic failure"))
        self.addCleanup(mock.patch.stopall)
        day = local_today() + timedelta(days=40)

        def twins():
            broken.stop()
            messages.post(self.db, self.ctx, self.mona.user_id, "هات الطلبية")
            messages.post(self.db, self.ctx, self.mona.user_id, "هات الطلبية", task=True)
        self.steps(TWINS.replace("DAY", f"{day:%d/%m/%Y}"), 1366, [first], breaks=broken.start, twins=twins)
        rows = self.db.all("SELECT kind, body, due_date FROM staff_messages WHERE from_user=? ORDER BY rowid", (self.ctx.user_id,))
        self.assertEqual([tuple(r) for r in rows], [("message", "هات الطلبية", None), ("task", "هات الطلبية", None),
                                                    ("task", "هات الطلبية", day.isoformat())])

    def test_what_a_person_typed_is_shown_as_he_typed_it(self):
        self.write("👍", "العملاء", "\u200b")
        messages.post(self.db, self.mona, self.ctx.user_id, "👍", task=True)
        self.write("بعدها")
        for lang, title in (("ar", "الرسائل والمهام"), ("en", "Messages and tasks")):
            with self.subTest(lang=lang):
                with self.db.transaction():
                    self.db.execute("UPDATE staff_messages SET seen_at=NULL")
                people.set_prefs(self.db, self.ctx, {"lang": lang})
                out = self.steps(AS_TYPED)
                self.assertEqual(out["title"], title)
                self.assertEqual(out["texts"], ["👍", "العملاء", "\u200b", "👍", "بعدها"])
                self.assertEqual(out["waits"], [0, "hidden"], "it can never be read, nor what comes after it")
                self.assertEqual(out["task"], "👍")
                self.assertEqual((out["reply"], out["note"]), ("Mona: العملاء", "(1) «هات 3 علبة»"), "the program's own words changed his")

    def test_the_page_stays_where_he_writes_and_the_button_takes_him_to_what_came(self):
        before = self.read_long_ago(20)
        sizes, steps = ("360x640 top", "390x664 top", "360x740 top", "1366x768 top", "390x844 bottom", "1200x560 right"), {}
        for size, bar in (z.replace("x", "h").split() for z in sizes):
            steps[bar + size] = lambda bar=bar: ui_settings.save(self.db, self.ctx, {"topbar": bar})
            steps[f"w{size}{bar}"] = lambda: self.many(6, "جديدة")
        out = self.steps(WRITING, 390, before, **steps)
        self.assertEqual(self.called_read() - set(before) - set(out["stays"]), set(), "called read, and the page moved it away at once")
        self.assertEqual(out["at"], {z: [z.split()[1], True, 0, "بكتب", 1] for z in sizes}, "the last number: how many heights the bar had")

    def test_what_waits_is_kept_for_the_one_who_wrote_it(self):
        for name in ("sara", "amal"):
            people.add_user(self.db, self.ctx, username=name, full_name=name.title(), password=PW, role_code="assistant")
        self.write("سؤال")
        people.set_prefs(self.db, self.ctx, {"logout_confirm": "off"})
        out = self.steps(AWAY)
        self.assertEqual(out["told"], "رسائلك إلى Mona لم تُرسل (3): افتح المحادثة لإعادة الإرسال")
        self.assertTrue(out["same"], "the page loaded itself again, and they were lost")
        self.assertEqual(out["waits"], "(3) «الأولى» · «التانية» · «التالتة»")
        self.assertEqual((out["order"], out["noteAfter"]), (["الأولى", "التانية", "التالتة", "الرابعة"], ""))
        self.assertEqual(len(out["asked"]), 1, "signed out over messages on their way, and not a word")
        self.assertIn("رسايل لسه ما اتبعتتش", out["asked"][0])
        self.assertEqual((out["colleague"], out["colleagueAsked"]), ("", []), "his colleague sees them")
        self.assertEqual((out["hisToAmal"], out["his"]), ("(1) «لأمل»", "(2) «سر 2» · «سر 3»"), "lost, or sent in another name")
        self.assertEqual(out["reload"], ["beforeunload"])
        rows = self.db.all("SELECT u.username who, m.body FROM staff_messages m JOIN users u ON u.id=m.from_user WHERE u.username<>'mona' ORDER BY m.rowid")
        self.assertEqual([tuple(r) for r in rows], [("owner", t) for t in ("الأولى", "التانية", "التالتة", "الرابعة", "سر 1", "لأمل", "سر 2", "سر 3")])

    def test_it_opens_at_the_first_unread_one_however_many_and_asks_for_no_page_he_needs_not(self):
        people.add_user(self.db, self.ctx, username="sara", full_name="Sara", password=PW, role_code="assistant")
        sara = self.login("sara", PW)
        for n in range(130):
            messages.post(self.db, self.ctx, self.mona.user_id, f"مني {n}")
        self.write("واحدة")
        for n in range(320):
            messages.post(self.db, sara, self.ctx.user_id, f"كتير {n}")
        out = self.steps(PAGES)
        self.assertEqual(out["mostlyHis"][0], 1, out)
        self.assertEqual(out["manyUnread"], [3, "كتير 0"], out)
