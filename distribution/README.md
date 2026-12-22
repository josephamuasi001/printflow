# Publishing a PrintFlow release (for Joseph)

Downloads come from the public repository **josephamuasi001/printflow-releases**.
It holds only installers and the download page, never the source code (this
repository stays private). Installed PrintFlow looks for updates at
`https://github.com/josephamuasi001/printflow-releases/releases/latest/download/latest.json`.

## Once: the update-signing key

Every update is signed with your private key; installed PrintFlow refuses any
update that is not. **Keep the key and its password safe; if you lose either,
installed copies can never be updated again (shops would reinstall by hand).**

1. The key in use is `%USERPROFILE%\.tauri\printflow-updater-2026.key`, protected by your
   own password (saved as the Windows user setting `TAURI_SIGNING_PRIVATE_KEY_PASSWORD`
   only while building). Never make a key with an example password such as
   `YOUR-PASSWORD`: anyone who reads it could sign fake updates.

2. Copy `printflow-updater-2026.key` (private) and the password to a USB drive and a
   password manager. Never commit them and never send them to anyone.
3. The public key (`printflow-updater-2026.key.pub`) goes into
   `src-tauri/tauri.conf.json` → `plugins.updater.pubkey` (Claude does this for you).

## Once: the public repository and the download page

1. On GitHub: **New repository** → name `printflow-releases` → **Public** → add a README.
2. Upload `index.html` from `release-upload\<version>\` to the repository's main branch.
3. **Settings → Pages** → Source: *Deploy from a branch* → `main` / root → Save.
   The page appears at `https://josephamuasi001.github.io/printflow-releases/`.

## Every release

1. Build, with the signing key set for this PowerShell window:

   ```powershell
   $env:TAURI_SIGNING_PRIVATE_KEY = Get-Content "$env:USERPROFILE\.tauri\printflow-updater-2026.key" -Raw
   # Your real password, saved once with:
   # [Environment]::SetEnvironmentVariable('TAURI_SIGNING_PRIVATE_KEY_PASSWORD', '<your password>', 'User')
   $env:TAURI_SIGNING_PRIVATE_KEY_PASSWORD = [Environment]::GetEnvironmentVariable('TAURI_SIGNING_PRIVATE_KEY_PASSWORD', 'User')
   npm run build:backend
   npm run tauri build
   ```

2. Edit `distribution\update-notes.txt` (what shop owners see in Settings → Updates), then:

   ```powershell
   .venv\Scripts\python.exe distribution\make_release_files.py
   ```

3. On GitHub, in `printflow-releases`: **Releases → Draft a new release**
   - Tag: `v0.6.0` (the version with a `v`), title `PrintFlow 0.6.0`
   - Description: paste `distribution\release-notes-github.md` (update it for the version)
   - Attach from `release-upload\0.6.0\`: `PrintFlow_0.6.0_x64-setup.exe`,
     `PrintFlow-Setup.exe` and `latest.json`
   - **Publish release** (it becomes "Latest").
4. Replace `index.html` in the repository with the new one from
   `release-upload\0.6.0\` (new version and fingerprint).
5. Check: open the download page on a phone and a PC; on a PC with the previous
   version, Settings → Updates must offer the new one.

The tag and the file names must match `latest.json` exactly, or installed copies
will not find the update.
