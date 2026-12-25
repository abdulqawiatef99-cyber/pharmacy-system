# Security & Privacy

## Implemented (and tested)
| Control | How | Test |
|---|---|---|
| Password storage | scrypt, random salt, params in hash, rehash on login when params change | `test_core.TestPasswords` |
| Password and PIN policy | A new password: ≥10 chars, not repetitive, and not only digits, a row of keys, a common word or the sign-in name (with or without digits). A new PIN: no run, repeat, pairs or year. A password or PIN already in use keeps working. | `test_easy_passwords.py`, `test_weak_password_rejected` |
| Failed password attempts | Bound concurrent verification. Record failures by account and peer, delay repeated errors, and alert owner and managers after five failures in 15 minutes. A valid password can still authenticate. | `test_failed_password_policy_has_no_account_wide_lockout` |
| User enumeration | same message + equalized hashing time for unknown users | `test_wrong_password_same_message_as_unknown_user` |
| Sessions | random 256-bit token, SHA-256 stored, 12h absolute + 2h idle expiry, revoke on logout / password change / org suspension | `TestAuth` |
| Cookie | HttpOnly, SameSite=Strict, Secure when `PHARM_COOKIE_SECURE=1` | `test_login_sets_httponly_cookie_and_headers` |
| CSRF | cookie-auth writes need `X-Requested-With: pharm`, logout included (#140) | `test_csrf_header_required_for_cookie_writes` |
| PIN sign-in | Same browser origin and JSON checks as password sign-in. Assistants and pharmacists get cashier permissions only. A PIN change revokes PIN sessions. | `test_pin_sign_in_applies_browser_origin_admission`, `test_pin_session_stays_bounded_and_pin_change_revokes_it` |
| Write approvals | The box says what the request does, in the server's words (`core/approval_words.py`): whose invoice, the goods, the money, what the customer will owe, the reason; and nothing the person signed in may not see already. The grant is bound to the exact write, and to the open sale or draft purchase as its box told of it: changed since, it is asked for again. It is reserved before execution. An authorized retry may replay a recorded result. | `test_approval_says_what.py`, `test_approval_as_shown.py`, `test_approval_checks_the_intent_before_the_action_starts`, `test_approved_response_replays_only_to_a_currently_authorized_request` |
| Read approvals | Bound to the method, the path, the permission and the session, for 90 seconds. An invoice someone else sold stays open to that session for ten minutes, with the figures of its return (they write nothing); the return itself always takes a PIN of its own. | `test_rv_d2_read_approval_bound.py`, `test_approval_says_what.py` |
| What an approval lends | Never settings, people, staff rights or payroll (`PASSWORD_SESSION_PERMISSIONS`): those answer 403 «sign in with the password» and no box opens. The owner's own money decision (`OWNER_DECISION`: an amount over the manager's limit, money from outside the accounts) is asked for by itself and lends none of his rights. The box offers only who holds what is asked; for a discount, only a limit that covers it. | `test_approver_pin_limits.py` |
| Wrong approver PINs | 20 a minute, and 20 a day (the pharmacy's day) for one approver: the box then stays closed for him, also for a right PIN and after a restart, until he signs in with his password. Counted from the audit log; the owner and managers get one notice. His account, his password and the quick PIN sign-in are never locked (owner 02/12). | `test_approver_pin_limits.py` |
| Safety warnings | Going on in spite of a high or critical warning takes a written reason (5 or 10 letters) and the right to do it: the person's own, or lent for this one sale by the PIN of whoever holds it. The log keeps the reason, who sold and who let it pass. What the law forbids has no way out. | `test_safety_way_out.py`, `test_safety.py` |
| Release updates | Signed manifests cover code and packages. The installed launcher rechecks both before execution. Production installer publication requires the pinned Authenticode signer. | `test_prepared_release_signature_is_checked_before_activation`, `test_installed_launcher_checks_publisher_proof_and_exact_release_files` |
| Owner sign-in | the owner's own password/PIN change needs his current password (users screen too); nobody else, not even with an owner approval, sets the owner's PIN (#131) | `test_sec_owner_credentials.py` |
| Authorization | permission checks inside services; roles per org | `test_permission_enforced_in_service`, `test_assistant_cannot_approve` |
| Tenant isolation | every query filtered by `ctx.org_id`; cross-tenant tests at service and HTTP level | `test_tenant_isolation` (×3), `test_cross_tenant_via_api` |
| Audit | append-only (DB triggers), written in the same transaction as the change | `TestAudit`, `test_edits_are_audited_and_original_kept` |
| Upload safety | magic-byte sniffing, size limit, storage path never from user input; a picture must open and hold at most 65 million pixels and a PDF must be whole, checked from their first bytes before anything is kept (`core/uploads.py`); a kept file is shown only as a picture or a PDF, anything else is a download | `test_upload_garbage_rejected`, `test_sniff_rejects_unknown`, `test_uploads_checked.py` |
| Request size before reading | JSON bodies and every upload route are refused from `Content-Length` before reading; a body without a length is read only up to the limit; uploads need a `Content-Length` (#140). JSON limit 256 KB, except the screen-table Excel export (8 MB; its rows are capped at 50,000) | `test_sec_misc_hardening.TestRequestSize`, `test_export_xlsx_size` |
| Spreadsheet bombs | an uploaded xlsx is refused if it unpacks past 256 MB or holds more than 5 million cells (a tiny file can declare a huge sheet) (#140) | `test_sec_misc_hardening.TestSpreadsheetBomb` |
| No personal data in the server log | the access log keeps the path, never the query string (customer search by phone or name) (#140) | `test_sec_misc_hardening.TestAccessLog` |
| Spreadsheet formula injection | every exported workbook (screen reports, items export, order suggestions, dead stock, import templates) passes through `core/xlsx_safe.as_text`: a string starting with `=` `+` `-` `@`, tab or CR is stored as text, never as a formula (#139). A control mark in a name is left out of the file instead of stopping it, and never hides a formula | `test_sec_xlsx_formulas.py`, `test_excel_stray_marks.py` |
| Host allowlist (DNS rebinding + the shop's own network) | every request whose `Host` is not `127.0.0.1`/`localhost`/`[::1]` from a loopback connection, the address the connection arrived on when that address is private (10/8, 172.16/12, 192.168/16, 100.64/10, IPv6 ULA, IPv6 link-local), or a name in `PHARM_ALLOWED_HOSTS` arriving on loopback or a private address, gets 403 `bad_host`; a connection that arrived on a VPN or public adapter is refused, and so is a loopback `Host` name sent from the network; a Host port must be the listening port (#136, #140 item 4) | `test_sec_host_header.py` |
| Headers | strict CSP (no inline script/style), nosniff, frame-ancestors none, no-store on API | API test |
| Errors | internal exceptions logged, generic message to client; malformed import fields and item ids answer 422, not 500 (#140) | handler, `TestBadFields` |
| Self-granting features | entitlements settable only by platform operator | `test_tenant_cannot_grant_itself` |
| AI data minimization | only the invoice image is sent; no customer data | design (ai_vision.py) |
| Secrets | API keys from environment only, never in DB/repo; pre-commit guard blocks data files and key-like strings | config.py, `scripts/check_secrets.py` |
| Audit tamper evidence | sha256 hash chain; `manage.py verify` detects edited rows and rows deleted in the middle even with raw DB access. The newest rows deleted from the end leave no trace in the chain itself, so every backup records the chain head in its manifest as an anchor outside the database (see *Audit anchor* below, #229) | `TestAuditChain`, `test_sec_audit_anchor.py` |
| No secrets in audit | password/token keys scrubbed at any depth | `test_no_secrets_in_audit` |
| Replay / double submit | Idempotency-Key on POSTs; domain-level ids for sale lines and payment | `TestApiHardening`, `TestSaleIdempotency` |
| Cross-tenant sweep | every id route called by another pharmacy with real ids: no 2xx, no data change | `test_isolation_sweep.py` |
| Import tenant safety | link decisions validated against the importing pharmacy | `test_import_cannot_touch_other_tenant` |
| Feature switches | a disabled tool answers 403 without affecting others | `test_feature_switch` |
| Backup integrity | backups verified on write and before restore; restore refuses tampered archives and keeps a pre-restore copy | `test_backup_resilience.py` |

## Audit anchor outside the database (#229)

A hash chain cannot see the newest rows deleted from its end: nothing after them remains to break, so the chain
still verifies from the first row. Every backup therefore records the last chained row (its sequence number and
hash) in its manifest, and the next backup and `manage.py verify` compare the live chain against it. A row that
the last backup held and the live database no longer has, or holds with a different hash, is reported as a
problem, the owner gets a notification (`audit.anchor_lost`), and the fact is copied into the next backup's
manifest so that deleting the old backup file does not erase the evidence with it.

The scheduled backup (hourly by default) is the part that reacts: it sends the owner the notification, writes the
`audit.anchor_lost` audit row, and copies the mismatch into the new backup's manifest. `manage.py verify` only
prints the same mismatch as a `PROBLEM:` line: it notifies nobody, writes no audit row and copies nothing, so a
check run by hand leaves no trace in the log.

Two limits, plainly:

1. **A restore hides a deletion made before the next backup.** Restoring an older backup puts a deliberately
   shorter chain in place, so a restore writes `audit-restore-marker.json` next to the database and an anchor
   older than that marker is ignored. The cost: if someone deletes the newest audit rows between a restore and
   the next backup, that same marker silences the comparison, and the next backup re-anchors on the shorter
   chain. The gap is one backup interval.
2. **The marker travels with a copied data folder.** It is a file inside the data folder, so a data folder
   copied from another machine carries the marker along, and anchors older than it stay ignored on the new
   machine until a new backup is written there.

## How often the whole chain is read (M-061)

Every backup used to re-read the whole audit log from row 1 when it checked the snapshot it had just written, and the
log is never trimmed. Now a clean full walk leaves a checkpoint (the newest verified row: its sequence number and
hash) in the program's memory only, never in the database, where whoever edits a row could edit the checkpoint too.
The check a backup runs on its own snapshot (`backup.create`: the scheduled backups, and also the ones made before an
update, a database update, an E-Stock move or by hand) then reads only the rows added since, once the checkpoint row
is still there with the same hash. A full walk runs again at least once a day (`audit.FULL_WALK_EVERY`), also on a
quiet day with nothing to back up, and every time while the chain is broken. Opening a backup to restore it, and
the update's own before / after comparison, always walk the whole chain.

What that changes, plainly:

1. **An old row (at or before the checkpoint) edited, deleted or renumbered below 1 without rewriting the hashes
   after it is found within a day**, at the next full walk, instead of at the next backup. A new row (after the
   checkpoint) edited, deleted or renumbered below 1, and the checkpoint row edited, are still found at once.
   (Corrected 10/12/2026 after an independent re-review: an old row renumbered below 1 or deleted was listed as
   found at once; it waits for the full walk like an edit.)
2. **What the chain itself cannot see stays as before.** A chain re-hashed consistently after an edit verifies
   clean on a full walk too; and the newest rows deleted (the checkpoint row included) leave a shorter chain that
   verifies clean — the checkpoint simply moves back to the new last row. Both are caught by the audit anchor
   above, at the next backup, exactly as before this change.
3. **The checkpoint lives in memory**, so every start of the program begins with a full walk.

Neither limit weakens what the anchor is for. It catches the easy case: someone opens the database file, deletes
or edits the last rows, and closes it. Someone who can also rewrite the backups, or plant a marker, is not
caught, because the anchor's evidence lives in those files; that person already has the file access that lets
them delete rows and drop the audit triggers, so the anchor never covered them.

## Review 2026-10-29 (LAN mode, local-only routes): no new defect
- First-run setup, first-run restore and PIN quick login accept only the PC itself (`req.client.host`,
  the TCP peer; uvicorn trusts forwarded headers only from 127.0.0.1). LAN mode is off by default,
  owner-only, audited, and its screen says not to enable it on a Wi-Fi open to customers.
- Retried money POSTs can no longer post twice (generic Idempotency-Key reservation, #23).
- Still open, see gaps below: plain HTTP in LAN mode (session cookies readable by anyone on the same
  Wi-Fi), no encryption at rest, no MFA.

## Known gaps (must close before multi-pharmacy / internet exposure)
1. **No HTTPS yet on the LAN.** Fine on `127.0.0.1`; phones on Wi-Fi need TLS (reverse proxy
   with a certificate) before use, also required for camera access. A reverse proxy on the same PC
   forwards to the program from `127.0.0.1` while carrying the phone's `Host` name, which the Host
   check refuses (#140 item 4). Either way out works alone: a `Host` rewrite to the PC's own address, or
   that name in `PHARM_ALLOWED_HOSTS`: a listed name is served on loopback and private addresses; a proxy on
   the PC arrives on loopback, so it still works (`Host: pharmacy.lan` from `127.0.0.1` is served once
   `pharmacy.lan` is allowlisted, with no rewrite). A trusted-proxy branch in `app/api/hostcheck.py` (read
   `X-Forwarded-Host` only from the proxy's own address) is the third way.
2. **Database file is not encrypted at rest.** Protect the PC (Windows account password, BitLocker).
   Customer/patient data (future sales phase) will raise this: evaluate SQLCipher or OS encryption.
3. **Backups are local files.** Need an off-machine copy (encrypted) + a scheduled restore test.
4. **No MFA** for owner accounts (planned with the cloud phase).
5. **Rate limiter is in-memory** (resets on restart; per-process). OK for a single node.
6. **No automated dependency/security scanning** in this environment (no network). Add to CI
   when the GitHub repo exists.
7. **Health data (clinical phases):** retention policy, consent, and the Egyptian Personal Data
   Protection Law (Law 151 of 2020) obligations must be reviewed with a lawyer before storing
   patient medication histories or voice recordings.

## After launch: designs, no code yet (from #131)
Each item needs a bigger change than is safe before the launch. The trade-offs are written down so the
choice can be made later without repeating the analysis.

### Backup encryption and PIN hashes (#138)
- **Now:** a backup is the whole database in clear (customers, staff password and PIN hashes); a 4–6 digit
  PIN hash falls to an offline attacker in minutes to hours.
- **Option A, PIN pepper (smaller):** PIN hashes become HMAC-SHA256(pepper, scrypt(pin)), with the pepper in a
  file outside the data folder (`%USERPROFILE%\.pharmacy\pin_pepper`), never in a backup. A stolen backup
  no longer gives the PINs. Cost: a restore on a new PC asks every user to set the PIN again (passwords
  still work), and losing the pepper file means the same.
- **Option B, encrypted backups (complete):** AES-GCM with a key derived (scrypt) from a backup password the
  owner chooses once; the restore screen asks for it. Protects customer data too. Cost: a forgotten password
  means a useless backup, so it needs a printed recovery code and a restore test at setup; the
  first-run restore and `manage.py restore` both change; a new dependency (`cryptography`) ships only through
  the installer.
- **Recommendation:** A first (cheap, no lost data risk), B with the off-site copy (flash drive / cloud).
  Meanwhile `BACKUP.md` should say plainly that a backup equals full access.

### LAN exposure (phones on the pharmacy Wi-Fi, #140 item 4)
- **Now (21/12/2026, ADR-031):** the shop network is served over HTTPS by the program itself, on a second port
  (`0.0.0.0:8443`), from a certificate authority this PC makes on first run and keeps in `data/tls/`; the phone
  trusts `pharmacy-root-ca.crt` once (the network screen downloads it, and it is copied to the owner's tools
  folder). The plain port stays for this device only (the cashier window, the launcher's health check, the
  installer's check), and a phone that opens the old plain address is redirected to https. The authority is
  never replaced quietly: a damaged or half-present certificate leaves the shop network closed (never plain
  http) with the exact file to fix on screen, and the device keeps working. `https: false` on the network
  screen is the kill switch back to the plain address as before. The camera needs no Chrome flag. A fresh
  install starts with HTTPS on; a config written before 21/12 (`{"lan": true}` with no `https` key) starts with
  it off, because that pharmacy is already selling from its phones over plain http and switching them by
  itself would stop them with a Chrome warning and no word about why — the owner presses «شغّل HTTPS للموبايل»
  after installing the certificate. The certificate is made and downloadable from the network screen either
  way, so the phone can be ready before the switch. The session cookie and the device cookie each have a second
  name on https (`pharm_sid_s`, `pharm_register_s`): a browser refuses to let a plain http response replace a
  Secure cookie of the same name, so without it a phone that signed in over https and then met https switched off
  looked signed in and got 401. Logout clears both names, and switching https on or off ends every session signed in
  from the shop network (a phone cannot delete the Secure cookie of the other connection, so an old one would
  come back with the old person's rights); this PC's own sessions stay. No HSTS is sent: a year on an address that may be a name
  would block going back to plain, and this program has to switch both ways.
- **Opening by a code (23/12/2026):** the network screen shows a square code; the phone's own camera opens
  `http://<PC>:8000/phone?k=<ticket>`. That page and its two files are the only thing the shop network gets in plain
  while https is on: no sign-in, no cookie, nothing of the pharmacy. The certificate is handed over there with a ticket
  only: 128 random bits, a quarter of an hour, in memory, made for whoever may change these settings while the screen is
  open; without it 404 (`app/core/phone_link.py`, `tests/test_open_by_code.py`). Not solved, and true of every authority
  of one's own: the phone takes the certificate over the shop's Wi-Fi before it can check anything, so somebody who
  already sits inside that network and rewrites its traffic in that minute could hand it another one. Whoever fears
  that copies the file by cable (the same screen, «التفاصيل»). The PC's own name (`<name>.local`, which Windows answers
  for since 1703) is in the certificate and in the Host check beside the addresses, and the page prefers it when the
  phone can find it, so a router that gives the PC another number changes nothing for that phone; for the others the
  certificate is made again for the new address within a minute, from the same authority, without a restart.
  «اسمح للهواتف» asks Windows (its own question, on the PC's screen, from this PC only) for one inbound rule: these two
  TCP ports, `remoteip=localsubnet`.
- **What the authority may sign for (21/12/2026, review):** the root carries a **critical** NameConstraints
  extension: DNS `localhost` and `.local` only, and the addresses of the shop's own network — 10.0.0.0/8,
  172.16.0.0/12, 192.168.0.0/16, 100.64.0.0/10, 127.0.0.0/8, fc00::/7, fe80::/10 and ::1/128, the same ranges
  the Host check calls the shop's network. No caller can widen that: a host name is never added to the permitted
  set, only `localhost` and `.local` are names this authority may sign for. An address outside those ranges is
  refused before any file is written; a *name* the owner set (PHARM_ALLOWED_HOSTS) that is not under `.local` is
  left out of the certificate, the certificate is issued for the rest, and the network screen names it. A certificate this root
  signs for anything else is refused at
  verification, whatever the key is used for, so the root cannot vouch for a public site if its key ever leaves
  the PC. `tests/test_tls_inside_program.py` proves it the hard way: a certificate minted from this very root for
  `www.example.com` and for `8.8.8.8` is refused by a client that trusts only this root ("permitted subtree
  violation"), while the program's own certificate and one for the shop's address verify. Two limits worth
  knowing: the constraint is enforced by the verifying client (proved here with OpenSSL, which is what the
  program and its tests use; Chrome/BoringSSL also enforces name constraints, and the phone is not testable from
  here), and a shop Wi-Fi that is **not** on a private range cannot be covered — a certificate for that address
  would be refused, so the program refuses to issue one and says so, and that pharmacy stays on plain http with
  the kill switch.
- **The private key on disk:** the four files live in `data/tls`. On Linux/macOS the program sets the two keys
  to `0600` itself (a test asserts it). On **Windows** `chmod` is a no-op: the keys are protected by the ACL they
  inherit from the data folder, which sits under the owner's own profile (`%LOCALAPPDATA%\PharmacyPlatform`), so
  another Windows user of the same PC cannot read them by default — but the program does not set or verify that
  ACL, and an administrator of the machine can read the file. That is a known limit, not a guarantee this code
  makes; the name constraints above are what keeps the key from being useful for anything but this shop's network.
- **Installing the authority on an Android phone (once per phone):** on the PC, network screen →
  «نزّل شهادة الصيدلية» (the same file is in the owner's tools folder as `pharmacy-root-ca.crt`). Put it in the
  phone's Downloads folder; WhatsApp cannot install it. On the phone: Settings → Security → Encryption and
  credentials → Install a certificate → **CA certificate** → choose the file. Android warns that a CA
  certificate allows network monitoring and asks for the screen lock: continue. Menu names differ by brand
  (Samsung, Xiaomi and stock Android each word the path differently). A phone without the certificate opens the
  page with `NET::ERR_CERT_AUTHORITY_INVALID` («الاتصال مش خاص») and the camera does not work.
- **Before that (still true of the plain port):** LAN mode binds `0.0.0.0` (every adapter, including Radmin VPN). The Host check
  (#136, PR #154) serves only the address the request arrived on, and only when that address is a private
  shop-network range (#140 item 4): a connection that arrived on the Radmin VPN adapter (26.x) or on a
  public address is refused, and a loopback `Host` name sent from the network is refused. The register and
  LAN screens list only the addresses the check serves, so the phone URL they print is one that answers.
- **Still open (design):** bind only to the shop LAN address the owner picks on the LAN screen (re-checked at
  every start, fallback to 127.0.0.1 if it is gone), plus a Windows Firewall rule for the Private profile only,
  added by the installer. The certificate half of this is done (above); the picked-address bind is not.
- **Trade-offs:** a DHCP address change hides the program from phones until the owner picks again (a fixed
  address on the router avoids it); the firewall rule needs admin once at install; certificate setup on each
  phone is a manual step. Until then: keep LAN mode off, or on only on a Wi-Fi with a password customers do
  not have.
- **Known limit:** a shop Wi-Fi that is not on a private range, or one whose DHCP handed out `169.254.x`
  link-local addresses, is refused for phones. The way out is `PHARM_ALLOWED_HOSTS` with that address
  (comma separated, then a restart): an IP address the owner names there is served on any adapter, but only
  when it is the address the request arrived on. A *name* listed there is served only on loopback or a
  private address, never on the Radmin adapter or a public address (security review 15/12, SA-02). The
  refusal message on screen names `PHARM_ALLOWED_HOSTS` for that reason.
  The hardening covers the Radmin adapter (26.x) and public addresses only: an overlay VPN that hands out
  private-range addresses (Tailscale's `100.64/10`, ZeroTier's `10.x`) still classifies as the shop's LAN,
  so it is served and printed. Keep such a VPN off the pharmacy PC.

### نسيان كلمة سر المالك (#151)
مفيش أي طريقة من الشبكة ولا كلمة سر افتراضية. الاسترجاع من جهاز الصيدلية نفسه بس (اللي قدامه الجهاز وفولدر البيانات):

```
cd /d "%LOCALAPPDATA%\Programs\PharmacyPlatform\program"
set PHARM_DATA_DIR=%LOCALAPPDATA%\PharmacyPlatform\data
"%LOCALAPPDATA%\Programs\PharmacyPlatform\python\python.exe" manage.py reset-owner-password
```

بيطلب كلمة السر الجديدة مرتين، وبيطبّق نفس شروط كلمة السر، وبيخرّج المالك من كل الأجهزة، وبيتسجّل في سجل التدقيق (`user.password_reset`, `via: local_cli`). لو فيه أكتر من مالك: `--username`.
