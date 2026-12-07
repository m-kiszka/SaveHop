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
  copied is one PCSX2 memory card (a `.ps2` file or a folder card) or one RPCS3 save folder.
  PCSX2 savestates are included only on request, since they need the same PCSX2 version.
- Remembers what was synced last time, so it knows which side changed. When both sides changed,
  or on the first sync when they differ, you decide which version to keep.
- Can also send a single save to the other machine without syncing anything else.
- Shows game titles read from the saves (`PARAM.SFO` for PS3, `icon.sys` for PS2 saves in
  folder cards). Saves inside `.ps2` file cards are not read.

Before a save is replaced, the old version is moved to a backups folder
(`%LOCALAPPDATA%\savehop\backups` on Windows, `~/.local/share/savehop/backups` on Linux).
The last 30 runs are kept. Deleted saves are not deleted on the other side. Syncing is refused
while PCSX2 or RPCS3 is running on either machine.

## Requirements

Python 3.9 or newer. SteamOS includes it; on Windows install it from python.org.

## Build

```
python build.py                    # dist/savehop.pyz
sh packaging/appimage/build.sh     # dist/savehop-x86_64.AppImage (on Linux or WSL)
```

The AppImage contains `savehop.pyz` and runs it with the system `python3`. The build script
downloads `appimagetool` on first use.

## Usage

Start SaveHop on both machines:

- Windows: `py savehop.pyz` (or double-click the file).
- Steam Deck, Desktop Mode: mark the AppImage as executable (Properties > Permissions) and
  double-click it, or run `python3 savehop.pyz` in Konsole.

A console window shows a link and the page opens in the browser. Keep the console window open;
closing it, or the Quit button, stops SaveHop.

1. On one machine, turn on **Allow connections**. It shows its address and a code.
2. On the other machine, enter them under **Sync with another machine** and click
   **Compare saves**. Pick what to copy and click **Sync**.
3. To copy one save only, use **Send a save** and choose the file or folder.

The connection uses port 28765, or the next free one if it is taken; the address shown then
includes the port. On Windows the firewall asks once whether Python may accept connections.

### Command line

```
python savehop.pyz detect                          # show the folders that were found
python savehop.pyz serve                           # same as "Allow connections"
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

## Notes

- A `.ps2` memory card file holds the saves of every game on it, so it is synced as a whole.
  If different games are saved on both machines between syncs, one version of the card has to
  win. Giving a game its own card avoids this.
- Traffic is plain HTTP on the local network, checked with the code shown by the serving
  machine. Turn **Allow connections** off when you are done.
- The browser page only accepts requests from the same computer, with the key from its link.

## Tests

```
python -m unittest discover -s tests -t .
```
