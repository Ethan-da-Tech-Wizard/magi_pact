# Security Policy

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities.
Use **GitHub Private Vulnerability Reporting** (`Security` tab -> `Report a vulnerability`) on this repository so maintainers can verify and patch the issue before public disclosure.

---

## Security Architecture (`MAGI_0` & `MAGI_1`)

- **Strict Loopback Binding:** Both `magi_1/herder_gui.py` and `magi_0/herder_gui.py` bind strictly to `127.0.0.1` — never exposed to LAN or WAN.
- **HTTPS / TLS 1.2+:** Local Herder GUIs support TLS 1.2+ with ECDSA P-256 loopback-only SAN certificates stored in `.magi_local/tls/` (`0600` key permissions on POSIX, excluded from Git and Syncthing).
- **Defense-in-Depth CSRF & Headers:** Mutating `POST` routes enforce loopback `Host` + `Origin` checks, per-session 256-bit `X-Herder-Token`, 64 KiB body caps, and strict browser security headers (`CSP`, `HSTS`, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `COOP`, `CORP`, `Permissions-Policy`).
- **Untrusted Peer Data Framing:** `magi_1` treats all peer outbox messages as untrusted data (ANSI/OSC/bidi control-character stripping + explicit data fences) and never auto-executes peer messages.
- **Symlink & Path-Traversal Guards:** All file reads and atomic writes reject symlinks in the path chain and prevent `..` or absolute path escapes.
- **Automated CI Security Gates:** Every push and PR runs `check_magi1.py` (Rule 16, claim collisions, PII/secrets, YARA threat scan, unit tests), `check_magi0.py`, GitHub **CodeQL**, **Gitleaks**, and **Bandit**.

## Threat Model Limits

- `MAGI_1` coordinates trusted or invited collaborators over a synced folder (Git/Syncthing/LAN). Never run untrusted code written by another peer without reviewing it first, and never place private personal files or credentials inside a shared `MAGI_1` directory.
