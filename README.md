# OM Workspace export fix for Wine

A small patch that makes **JPEG and TIFF export work in OM Workspace on Linux under Wine**.

Without the patch, OM Workspace runs under Wine, but every export ends with an error like
"Export failed" or "An unexpected error has occurred", and no file is written. With the patch,
export works normally. In a test, a TIFF exported under Wine was bit-identical to the same
image exported under Windows.

- One small Python script, no extra packages needed
- Changes a few bytes in a single file (`OlyImgView.dll`)
- Keeps a backup of the original file and can undo the change at any time
- Patches only the exact code it knows; newer versions can be patched on request with `--force`

> This is an unofficial community fix. It is not affiliated with or endorsed by OM Digital
> Solutions or OLYMPUS. Use it at your own risk.

## Requirements

- OM Workspace installed in a Wine prefix (it must already start under Wine)
- Python 3.8 or newer (preinstalled on most Linux distributions; check with `python3 --version`)

Tested with OM Workspace **2.5.0.11** and Wine **11.0 (Staging)**.

## Quick start

1. **Close OM Workspace** (and make sure no part of it is still running: `wineserver -k`).

2. **Find the installation folder.** It is the folder that contains `OlyImgView.dll` and
   `OM Workspace.exe`. If you are not sure where it is, search for it:

   ```sh
   find ~/.wine -name OlyImgView.dll
   ```

   If you use a different Wine prefix (for example from Bottles or Lutris), search in that
   prefix instead of `~/.wine`.

3. **Copy `omws_wine_patch.py` into that folder and run it there:**

   ```sh
   cd "/path/to/OM Workspace"
   python3 omws_wine_patch.py
   ```

   Expected output:

   ```text
   OlyImgView.dll: original  sha256 40ee75eb...
   backup: OlyImgView.dll.orig
   now: patched
   ```

4. **Start OM Workspace and export as usual.** Starting an export now takes about one second
   longer than on Windows; that is expected.

## Check the state

```sh
python3 omws_wine_patch.py status
```

| Result | Meaning |
|---|---|
| `original` | Not patched yet. Run the script without arguments to patch. |
| `patched` | The fix is installed. Nothing else to do. |
| `unknown` | Different code layout, probably another version. Nothing was changed. `status` also tells you whether `--force` can patch it (see below). |

Running the script again on a patched file does nothing, so it is safe to run it twice.

## Other or newer versions: `--force`

By default the script patches only the exact code sequence of the tested version. A newer
version of OM Workspace may contain the same logic in a slightly different form (for example
another register or a different jump distance). The script then reports `unknown` and does
nothing.

`--force` uses a more tolerant search for such versions:

```sh
python3 omws_wine_patch.py status     # shows "patchable with --force: ..." or the reason why not
python3 omws_wine_patch.py --force
```

How `--force` finds the right place:

1. It reads the import table of `OlyImgView.dll` and looks up the Windows function
   `WaitForInputIdle`.
2. It finds every call of that function and keeps those that are directly followed by the
   timeout check (`cmp eax, 0x102`) and a conditional jump.
3. It patches only if there is **exactly one** such place. Otherwise it stops and changes nothing.

At that place it disables the abort on timeout and, if it finds the wait time right before the
call, sets it to 0 ms. Supported jump forms: `jne`/`je`, short and near.

Things to know:

- `--force` is meant for versions that were not tested. It was verified on the tested version
  (same result as the normal patch) and on modified test files, not on a real newer release.
  Test an export afterwards.
- If the output says `wait time not found`, the export still works, but each export starts up
  to 10 seconds later.
- The backup `OlyImgView.dll.orig` is created as usual, and `revert` works as usual.
- If an update introduces a real change in how export works, the patch may not be enough. In
  that case, please open an issue (see Troubleshooting).

## Undo the patch

```sh
python3 omws_wine_patch.py revert
```

This restores the original bytes. For files patched with `--force`, it restores the backup
`OlyImgView.dll.orig`, but only if the backup belongs to the same file version (to avoid
putting an old file into an updated installation). The backup stays in the folder.

## After an update of OM Workspace

An update replaces `OlyImgView.dll` with a fresh copy, so the fix is gone. Run the script again.
If it reports `unknown`, check `status` and try `--force` (see above).

Note: an old `OlyImgView.dll.orig` from the previous version is not overwritten. Delete it
before patching the new version, so the backup matches the new file.

## Troubleshooting

**"OlyImgView.dll not found; run this script inside the installation folder"**
You ran the script in the wrong folder. `cd` into the folder that contains `OlyImgView.dll`
(see step 2) and run it again.

**"unknown code layout (other version?). Nothing was changed."**
Your OM Workspace version differs from the tested one. Run `status`; if it says
`patchable with --force`, run `python3 omws_wine_patch.py --force`.

**"cannot patch: found 0 matching code locations, expected exactly 1"**
Even the tolerant search did not find a unique place. The script changed nothing. Please open
an issue and mention the version (Help > About) and the full output of
`python3 omws_wine_patch.py status`.

**"... does not belong to this OlyImgView.dll (other version?); not restoring"**
The backup is from another version. Reinstall OM Workspace (or its update) to get the
original file back.

**Export still fails after patching**
- Run `wineserver -k` to end leftover background processes from earlier failed exports, then
  start OM Workspace again. An old helper process can block the next export.
- Check that `status` reports `patched`.
- Make sure the target folder for the export exists and is writable.

**Can I copy a patched `OlyImgView.dll` to another computer instead?**
Only if both installations have exactly the same OM Workspace version. Compare the `sha256`
values first. Running the script is the safer way because it checks the version for you.

**Do I need this on Windows?**
No. Export works on Windows without the patch. The patch does not change the exported images;
it only changes how long OM Workspace waits for its export helper to start.

## How it works

For every export, OM Workspace starts a helper program (`cmdBatch.exe`) and then waits up to
10 seconds until Windows reports that the helper is "ready for input" (`WaitForInputIdle`).
The helper never creates a message loop before it receives its first job. Windows tolerates
this, but under Wine the helper is never reported as ready, the 10 seconds run out, and
OM Workspace gives up without sending the export job.

Right after that wait, OM Workspace already retries the connection to the helper every 10 ms
until it succeeds. So the wait is not needed. The patch changes two values in the code that
performs it:

| What | Original bytes | Patched bytes | Effect |
|---|---|---|---|
| Wait time | `BA 10 27 00 00` | `BA 00 00 00 00` | 10000 ms becomes 0 ms |
| Abort on timeout | `75 38` | `EB 38` | Conditional jump becomes an unconditional jump, so a timeout no longer aborts the export |

The script searches the file for this exact code sequence and patches only if it finds it
exactly once. With `--force`, it locates the same logic through the import table instead (see
"Other or newer versions").

## Tested file versions

| File | SHA-256 |
|---|---|
| `OlyImgView.dll` 2.5.0.11, original | `40ee75ebe551bf44b4bb835df1813d18b9325d50c765c87b9de685e41fdd3afa` |
| `OlyImgView.dll` 2.5.0.11, patched | `4ff2197861856cc06e5cc5948c3a48e6c5c95598093a7b00b6ed16e1bd686d8c` |

## What this repository does not contain

No files from OM Workspace are included. The script only modifies your own installation.

## License

The script and this documentation are released under the [MIT License](LICENSE). You may
use, modify and share them freely.

## Trademarks

OM Workspace, OM SYSTEM and OLYMPUS are trademarks of their respective owners. They are used here
only to describe what this patch is compatible with.
<br></br>
<p align="center">
  <a href="https://www.buymeacoffee.com/vornoff"><img src="https://img.buymeacoffee.com/button-api/?text=Buy%20me%20a%20d%C3%B6ner&amp;emoji=%F0%9F%A5%99&amp;slug=vornoff&amp;button_colour=941F29&amp;font_colour=FFF3D6&amp;font_family=Cookie&amp;outline_colour=000000&amp;coffee_colour=ffffff" alt="Buy me a döner" /></a>
</p>
