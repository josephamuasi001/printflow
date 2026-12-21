# PrintFlow 0.5.0: several shops on one PC

A PC running PrintFlow can now hold more than one shop, switch between them,
start a new shop, and move a shop to another PC. This is for a PC that
changes hands between shops, or a person who looks after more than one shop.

**No database change.** There is no new migration; every shop's database
stays at **0014**.

## How shops are kept apart
- Every shop has its **own folder**, holding its database, documents,
  backups and logs. Staff, prices, customers, orders and files are never
  shared between shops.
- The shop that was already on the PC stays exactly where it was, in
  `%LOCALAPPDATA%\com.printflow.app`. Nothing is moved or rewritten.
- Shops created later go in `%LOCALAPPDATA%\com.printflow.app\shops\<id>\`.
- `shops.json` only remembers the shops' names and which shop was open last.
  If that file is lost, no shop is lost: the names come back when each shop
  is next opened.
- **One shop is open at a time.** Its customer portal, QR code and daily
  backup are that shop's.

## What people see
- **Choose your shop** appears when PrintFlow starts, if the PC has more than
  one shop. It lists the shops by name only, marks the open one, and offers
  **Create a new shop** after a confirmation.
- **Switch shop** in the user menu signs out and returns to the list.
- **The sign-in screen** always offers *Another shop? Switch shop or create
  a new one*.
- **A new shop** gets the usual *Create your shop* steps, with *Back to the
  shops on this PC* on the first step.

## Moving a shop off a PC
This is for when the PC goes to another shop. The owner opens **Settings →
Move this shop off this PC**, chooses the **Desktop** or a **USB drive**,
enters their password and types the shop's name. PrintFlow then:
1. records the move in the audit log (so the copy carries the record);
2. writes a copy folder, such as `PrintFlow shop - Faya Consult -
   2026-12-21 1530`, holding:
   - a checked copy of the database;
   - every document and backup;
   - `printflow-shop.json`, which lists every file with its fingerprint, the
     shop's name and its installation id;
3. reads every file back to check it;
4. signs everyone out, closes the shop and checks the copy again. The copy
   must be undamaged, belong to this shop, and hold every file the shop has;
5. **only then** removes the shop from the PC and opens another shop.

**If anything fails, nothing is removed**, and PrintFlow says why:
- a wrong password, which counts toward the account lock;
- a mistyped name;
- a USB drive that was unplugged;
- not enough free space;
- a file added after the copy was made.

This is the only place PrintFlow ever deletes a shop's data. It happens only
at the owner's request and only after a checked copy exists.

## Bringing a shop in
On **Choose your shop**, choose **Bring in a shop from a copy**. PrintFlow
lists the copies on the Desktop and USB drives. **Bring in** checks the copy,
copies it into a new shop folder, checks every file again, and opens the
shop. Its staff sign in with their own accounts.

## Safety notes
- Copies are only written to, and read from, the Desktop or the top folder
  of a USB drive. PrintFlow finds those places itself; no folder path typed
  or sent from the screen is trusted.
- A copy that has been changed, that is missing files, that holds extra
  files, or that belongs to another shop is refused.
- Two variables exist only for the automated test:
  - `PRINTFLOW_TEST_ROOT` (desktop app) is read only by development builds;
  - `PRINTFLOW_TEST_COPY_PLACES` (backend) is read only when running from
    source.

  The installed app ignores both.

## Upgrading from 0.4.0
1. Close PrintFlow. Copy `%LOCALAPPDATA%\com.printflow.app` to a USB drive.
2. Build the installer:
   - `npm run build:backend`
   - `npm run tauri build`
3. Run `PrintFlow_0.5.0_x64-setup.exe` and install into the same folder.
4. Start PrintFlow. If there is one shop, nothing changes apart from the
   *Switch shop* links.

## Verification
- **Backend tests:**
  - copies, checks, tampering, a different shop, bringing in;
  - password and name checks, Owner/Admin only;
  - helpers that accept only listed copies;
  - the test-only switch being ignored by the installed backend;
  - the 126-route permission count.
- **Rust tests:**
  - the list of shops, folder ids and damaged-list recovery;
  - removing a shop, where the first shop keeps the shared log and list;
  - hiding an empty first slot while other shops exist.
- **Browser checks:**
  - Choose your shop, Switch shop and Create a new shop against three real
    backends;
  - Move off through Settings, with a real copy, a wrong password refused,
    and the copy listed for Bring in.
- **End to end on the real desktop app** (development build), in a throwaway
  folder with test places for the Desktop and USB drive:
  1. create two shops;
  2. switch between them;
  3. move the first shop off and check it is removed, with only the other
     shop left in the list;
  4. bring it back in and sign in with its own account.

  The real data folder was left untouched (timestamps compared before and
  after).

Still to check on a shop PC: moving off to a real USB drive and bringing the
shop in on a second PC.
