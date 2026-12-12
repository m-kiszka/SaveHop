# SaveHop

Copies PCSX2 and RPCS3 saves between two computers on the same local network, for example a
Windows PC and a Steam Deck with EmuDeck. Written in Python with the standard library only.

This project was written with the help of an AI assistant.

## What it does

- Finds the save folders of PCSX2 and RPCS3 on each machine:
  - PCSX2: the `[Folders]` section of `inis/PCSX2.ini` (Windows: `Documents\PCSX2` or a
    portable install; Linux: `~/.config/PCSX2` or the Flatpak folder). EmuDeck points it to
    `~/Emulation/saves/pcsx2/saves`.
  - RPCS3: `dev_hdd0/home/00000001/savedata`, following `vfs.yml`. EmuDeck moves `dev_hdd0`
    to `~/Emulation/storage/rpcs3/dev_hdd0`.
  - Any folder can also be set by hand.
- Compares the saves on both machines and copies them in either direction. The unit that is
  copied is one PCSX2 memory card file (`.ps2`), one save inside a PCSX2 folder card
  (`Card.ps2/BASLUS-21265`), or one RPCS3 save folder. A folder card that is missing on the
  other machine is created there with the card's `_pcsx2_superblock`.
  PCSX2 savestates are included only on request, since they need the same PCSX2 version.
- Remembers what was synced last time, so it knows which side changed. When both sides changed,
  or on the first sync when they differ, you decide which version to keep.
- Can also send a single save to the other machine without syncing anything else.
- Finds other machines on the network that have **Allow connections** turned on (any number,
  Windows or Linux), and remembers the code of machines it has connected to before.
- Lists the backups and puts any of them back.
- Shows game titles read from the saves (`PARAM.SFO` for PS3, `icon.sys` for PS2 saves in
  folder cards). Saves inside `.ps2` file cards are not read.

Before a save is replaced, the old version is moved to a backups folder
(`%LOCALAPPDATA%\savehop\backups` on Windows, `~/.local/share/savehop/backups` on Linux).
The last 30 runs are kept, and the **Backups** section of the page can restore any of them
(the version it replaces is backed up as well). Deleted saves are not deleted on the other side. Syncing is refused
while PCSX2 or RPCS3 is running on either machine.

## Requirements

`SaveHop.exe` on Windows needs nothing else. `savehop.pyz` and the AppImage need Python 3.9
or newer; SteamOS includes it.

## Build

```
python build.py                    # dist/savehop.pyz
packaging\windows\build.cmd        # dist\SaveHop.exe (needs: python -m pip install pyinstaller)
sh packaging/appimage/build.sh     # dist/savehop-x86_64.AppImage (on Linux or WSL)
```

The AppImage contains `savehop.pyz` and runs it with the system `python3`. The build script
downloads `appimagetool` on first use.

## Usage

Start SaveHop on both machines:

- Windows: double-click `SaveHop.exe`, or run `py savehop.pyz`. SmartScreen may warn about
  an unsigned program the first time ("More info" > "Run anyway").
- Steam Deck, Desktop Mode: mark the AppImage as executable (Properties > Permissions) and
  double-click it, or run `python3 savehop.pyz` in Konsole.

A console window shows a link and the page opens in the browser. Keep the console window open;
closing it, or the Quit button, stops SaveHop.

1. On one machine, turn on **Allow connections**. It shows its address and a code.
2. On the other machine, click **Find machines** and pick it, or type its address. Enter the
   code and click **Compare saves**. Pick what to copy and click **Sync**.
3. To copy one save only, use **Send a save** and choose the file or folder.

The connection uses port 28765, or the next free one if it is taken; the address shown then
includes the port. Finding machines uses UDP broadcasts on port 28765 within the local network.
On Windows the firewall asks once whether SaveHop (or Python) may accept connections; allow it
for private networks, otherwise the machine cannot be found or reached.

### Command line

```
python savehop.pyz detect                          # show the folders that were found
python savehop.pyz serve                           # same as "Allow connections"
python savehop.pyz find                            # list machines that allow connections
python savehop.pyz card Mcd001.ps2                  # list the saves in a .ps2 card file
python savehop.pyz card Mcd001.ps2 --export BASLUS-21265 --to <memcards>/Sims2.ps2
python savehop.pyz sync 192.168.1.50 --token CODE  # compare and sync with a machine that serves
```

`sync` options: `--dry-run`, `--prefer newer|local|remote` (resolve conflicts), `--states`,
`--only pcsx2|rpcs3`, `-y`, `--force`.

### Folders set by hand

**Change folder** in the page writes `config.json` in the data folder. It can also be edited
directly:

```json
{"paths": {"pcsx2/memcards": "D:/PCSX2/memcards", "rpcs3/savedata": "D:/RPCS3/dev_hdd0/home/00000001/savedata"}}
```

`card` only reads the `.ps2` file. `--export` copies one save into a folder card and creates
the card (with block 0 of the image as its `_pcsx2_superblock`) when it does not exist yet.
This is new: check the result in PCSX2 before deleting anything.

## Notes

- A `.ps2` memory card file holds the saves of every game on it, so it is synced as a whole.
  If different games are saved on both machines between syncs, one version of the card has to
  win. Folder cards do not have this problem: each save in them is synced on its own.
- Both machines need the same SaveHop version; a mismatch is reported when connecting.
- Traffic is plain HTTP on the local network, checked with the code shown by the serving
  machine. Turn **Allow connections** off when you are done.
- The browser page only accepts requests from the same computer, with the key from its link.

## Tests

```
python -m unittest discover -s tests -t .
```

## License

MIT, see [LICENSE](LICENSE).
