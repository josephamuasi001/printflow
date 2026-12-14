# Common-password list: source and licence

`common-passwords.txt` lets PrintFlow reject common passwords **offline**. It is
bundled with the application; nothing is downloaded while PrintFlow runs.

## Source (pinned, not a moving branch)

| | |
|---|---|
| Project | SecLists, by Daniel Miessler and contributors |
| Repository | https://github.com/danielmiessler/SecLists |
| Commit | `e013ffa2901c3695bcea229802468c733c836a69` (2026-12-14) |
| File | `Passwords/Common-Credentials/100k-most-used-passwords-NCSC.txt` |
| Exact URL | https://raw.githubusercontent.com/danielmiessler/SecLists/e013ffa2901c3695bcea229802468c733c836a69/Passwords/Common-Credentials/100k-most-used-passwords-NCSC.txt |
| Source file SHA-256 | `c2e5696882c603b76bb67a47ee970897e5a76fc4c3f5547abe3d0ca340c576e0` (99,839 entries) |

According to its file name, the list is the UK National Cyber Security Centre's
"100k most used passwords", derived from Have I Been Pwned's Pwned Passwords
data. SecLists does not document its origin further.

## How the bundled file was made

1. Download the file above, at the pinned commit.
2. Keep only entries of **at least 10 characters** (Python `len`, i.e.
   characters, not bytes). Shorter passwords are already rejected by the
   minimum-length rule.
3. Normalise each entry as PrintFlow compares passwords: Unicode NFKC, then
   `casefold()` (see `normalise()` in `../passwords.py`).
4. Remove duplicates created by step 3, keeping the first occurrence (the
   source is ordered from most to least common).
5. Write one entry per line, UTF-8, LF line endings.

Result: 9,126 entries, 106,125 bytes.

Bundled file SHA-256 (LF line endings): `916743d7a4d8af3440f7b3e3c009558e84310a0c8d97d8d62ea46bf8da16aca6`

`tests/test_auth_passwords.py` checks this hash (after converting any CRLF line
endings that Git may produce on checkout), the entry count and the filtering.

## Licence

SecLists is distributed under the MIT License, reproduced here as required:

```
MIT License

Copyright (c) 2018 Daniel Miessler

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

Not verified: the licence terms of the original NCSC publication itself. The
list contains only bare password strings (no usernames or other personal data).
