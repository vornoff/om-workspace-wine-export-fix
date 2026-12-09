#!/usr/bin/env python3
"""Make JPEG/TIFF export of the raw developer work under Wine.

The GUI starts its batch helper process for every export and waits up to 10 s for it
to become input-idle. The helper has no message loop before its first job, so under
Wine the wait always times out and the export is aborted. This patch sets the wait to
0 ms and ignores the timeout; the GUI retries the pipe connection every 10 ms anyway.

Run it inside the installation folder:

  python3 omws_wine_patch.py             patch OlyImgView.dll, keep OlyImgView.dll.orig
  python3 omws_wine_patch.py --force     also patch versions with different code layout
  python3 omws_wine_patch.py status      show the current state
  python3 omws_wine_patch.py revert      undo the patch

Requires Python 3.8+, no third-party packages.
SPDX-License-Identifier: MIT
"""
import hashlib
import os
import re
import shutil
import struct
import sys

DLL = 'OlyImgView.dll'
BACKUP = DLL + '.orig'

# mov edx,10000 ; mov rcx,[rdi] ; call [rip+x] (WaitForInputIdle) ; cmp eax,0x102 ; jne +0x38
ORIGINAL = re.compile(rb'\xba\x10\x27\x00\x00\x48\x8b\x0f\xff\x15....\x3d\x02\x01\x00\x00\x75\x38', re.S)
# same sequence with wait 0 ms and an unconditional jump
PATCHED = re.compile(rb'\xba\x00\x00\x00\x00\x48\x8b\x0f\xff\x15....\x3d\x02\x01\x00\x00\xeb\x38', re.S)
JUMP = 19  # offset of the jne/jmp opcode inside the sequence
CMP_TIMEOUT = b'\x3d\x02\x01\x00\x00'  # cmp eax, 0x102 (WAIT_TIMEOUT)


# ---------------------------------------------------------------- known layout

def find(data):
    orig = [m.start() for m in ORIGINAL.finditer(data)]
    patched = [m.start() for m in PATCHED.finditer(data)]
    if len(orig) == 1 and not patched:
        return 'original', orig[0]
    if len(patched) == 1 and not orig:
        return 'patched', patched[0]
    return 'unknown', None


def patch_known(data, pos):
    data[pos + 1:pos + 5] = b'\x00\x00\x00\x00'
    data[pos + JUMP] = 0xeb


def unpatch_known(data, pos):
    data[pos + 1:pos + 5] = b'\x10\x27\x00\x00'
    data[pos + JUMP] = 0x75


# ---------------------------------------------------------------- any layout

def pe_layout(data):
    """Return (image_base, sections, rva_to_offset) of a 64-bit PE file."""
    if data[:2] != b'MZ':
        raise ValueError('not a PE file')
    pe = struct.unpack_from('<I', data, 0x3c)[0]
    if data[pe:pe + 4] != b'PE\0\0':
        raise ValueError('not a PE file')
    nsec, optsize = struct.unpack_from('<H', data, pe + 6)[0], struct.unpack_from('<H', data, pe + 20)[0]
    opt = pe + 24
    if struct.unpack_from('<H', data, opt)[0] != 0x20b:
        raise ValueError('not a 64-bit PE file')
    base = struct.unpack_from('<Q', data, opt + 24)[0]
    secs = []
    for i in range(nsec):
        s = opt + optsize + 40 * i
        vsize, va, rsize, raw = struct.unpack_from('<IIII', data, s + 8)
        flags = struct.unpack_from('<I', data, s + 36)[0]
        secs.append((va, max(vsize, rsize), raw, rsize, flags))

    def rva_to_offset(rva):
        for va, size, raw, rsize, _ in secs:
            if va <= rva < va + size and rva - va < rsize:
                return raw + rva - va
        raise ValueError('address outside file')
    return base, secs, rva_to_offset, opt


def import_slot(data, dll_name, func_name):
    """RVA of the import address table slot of dll_name!func_name."""
    base, secs, off, opt = pe_layout(data)
    imp_rva = struct.unpack_from('<I', data, opt + 112 + 8)[0]  # data directory 1
    d = off(imp_rva)
    while True:
        ilt, _, _, name_rva, iat = struct.unpack_from('<IIIII', data, d)
        if not name_rva:
            return None
        name = data[off(name_rva):data.index(b'\0', off(name_rva))].decode('ascii', 'replace')
        if name.lower() == dll_name:
            t = off(ilt or iat)
            for i in range(100000):
                entry = struct.unpack_from('<Q', data, t + 8 * i)[0]
                if not entry:
                    break
                if entry >> 63:
                    continue
                p = off(entry & 0x7fffffff) + 2
                if data[p:data.index(b'\0', p)] == func_name.encode():
                    return iat + 8 * i
        d += 20


def find_any(data):
    """Locate the input-idle wait by its import and the following timeout check.

    Returns a list of edits [(offset, original_bytes, new_bytes)] and a description,
    or raises ValueError.
    """
    _, secs, _, _ = pe_layout(data)
    slot = import_slot(data, 'user32.dll', 'WaitForInputIdle')
    if slot is None:
        raise ValueError('WaitForInputIdle is not imported')
    sites = []
    for va, size, raw, rsize, flags in secs:
        if not flags & 0x20000000:  # executable sections only
            continue
        for m in re.finditer(rb'\xff\x15', data[raw:raw + rsize]):
            c = raw + m.start()
            rel = struct.unpack_from('<i', data, c + 2)[0]
            if va + (c - raw) + 6 + rel == slot:
                sites.append(c)
    edits, notes = [], []
    for c in sites:
        e = c + 6
        if data[e:e + 5] != CMP_TIMEOUT:
            continue
        j = e + 5
        op = data[j]
        if op == 0x75:                                   # jne rel8: continue, else abort
            jump = [(j, bytes([0x75]), bytes([0xeb]))]
        elif op == 0x74:                                 # je rel8: abort
            jump = [(j, data[j:j + 2], b'\x90\x90')]
        elif op == 0x0f and data[j + 1] == 0x85:         # jne rel32
            jump = [(j, data[j:j + 2], b'\x90\xe9')]
        elif op == 0x0f and data[j + 1] == 0x84:         # je rel32
            jump = [(j, data[j:j + 6], b'\x90' * 6)]
        elif op == 0xeb or data[j:j + 2] in (b'\x90\x90', b'\x90\xe9'):  # already patched
            jump = [(j, data[j:j + 2], data[j:j + 2])]
        else:
            continue
        wait, wait_note = [], 'wait time not found (export starts up to 10 s later)'
        for k in (5, 8, 9):                              # mov edx,imm32 [; mov rcx,...] ; call
            b = c - k
            if data[b] == 0xba and (k == 5 or data[b + 5] in (0x48, 0x49, 0x4c)):
                wait = [(b + 1, data[b + 1:b + 5], b'\0\0\0\0')]
                wait_note = 'wait 0 ms'
                break
        edits.append(jump + wait)
        notes.append(f'call at file offset 0x{c:x}, jump 0x{op:02x}, {wait_note}')
    if len(edits) != 1:
        raise ValueError(f'found {len(edits)} matching code locations, expected exactly 1')
    return edits[0], notes[0]


# ---------------------------------------------------------------- commands

def write(data):
    with open(DLL, 'wb') as f:
        f.write(data)


def backup():
    if not os.path.exists(BACKUP):
        shutil.copy2(DLL, BACKUP)
        print(f'backup: {BACKUP}')


def revert(data, state, pos):
    if state == 'patched':
        unpatch_known(data, pos)
        write(data)
        return 'original'
    if not os.path.exists(BACKUP):
        raise SystemExit('cannot revert: unknown code layout and no backup file')
    with open(BACKUP, 'rb') as f:
        orig = f.read()
    diff = sum(a != b for a, b in zip(orig, data)) if len(orig) == len(data) else None
    if diff is None or diff > 16:
        raise SystemExit(f'{BACKUP} does not belong to this {DLL} (other version?); not restoring')
    write(bytearray(orig))
    return 'restored from backup'


def main():
    args = sys.argv[1:]
    force = '--force' in args
    args = [a for a in args if a != '--force']
    cmd = args[0] if args else 'apply'
    if cmd not in ('apply', 'status', 'revert') or len(args) > 1:
        raise SystemExit(__doc__)
    if not os.path.isfile(DLL):
        raise SystemExit(f'{DLL} not found; run this script inside the installation folder')
    with open(DLL, 'rb') as f:
        data = bytearray(f.read())
    state, pos = find(data)
    print(f'{DLL}: {state}  sha256 {hashlib.sha256(data).hexdigest()}')

    if cmd == 'status':
        if state == 'unknown':
            try:
                edits, note = find_any(data)
                done = all(data[o:o + len(new)] == new for o, _, new in edits)
                print(('looks patched' if done else 'patchable with --force') + f': {note}')
            except ValueError as err:
                print(f'not patchable: {err}')
        return
    if cmd == 'revert':
        if state != 'original':
            print('now:', revert(data, state, pos))
        return

    if state == 'patched':
        return
    if state == 'original':
        backup()
        patch_known(data, pos)
        write(data)
        print('now:', find(data)[0])
        return
    if not force:
        raise SystemExit('unknown code layout (other version?). Nothing was changed.\n'
                         'Run "python3 omws_wine_patch.py status" for details, then '
                         '"python3 omws_wine_patch.py --force" to patch anyway.')
    try:
        edits, note = find_any(data)
    except ValueError as err:
        raise SystemExit(f'cannot patch: {err}. Nothing was changed.')
    if all(data[o:o + len(new)] == new for o, _, new in edits):
        print(f'already patched: {note}')
        return
    backup()
    for o, old, new in edits:
        data[o:o + len(new)] = new
    write(data)
    print(f'now: patched (--force): {note}')


if __name__ == '__main__':
    main()
