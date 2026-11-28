# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 OpenAula contributors
import sys
rows=[]
for l in open('hidlog.txt'):
    p=l.split()
    if len(p)<5 or 'MARK' in l: continue
    h=p[5] if len(p)>5 else ""; b=bytes.fromhex(h); b=b+bytes(int(p[4][4:])-len(b))
    rows.append((float(p[0]),p[3],b))
t0=rows[0][0]
prev={}
for t,k,b in rows:
    cmd=b[1]; key=(k,cmd&0x7f,b[2])
    hdr=b[:8].hex(' ')
    tail=b[-2:].hex()
    print(f"{t-t0:7.2f} {k:7} len={len(b):3} hdr={hdr} tail={tail}")
    if key in prev:
        o=prev[key]; d=[(i,o[i],b[i]) for i in range(min(len(o),len(b))) if o[i]!=b[i]]
        if d: print("        diff vs prev same cmd/page:", ' '.join(f"@{i}:{x:02x}->{y:02x}" for i,x,y in d[:40]))
    prev[key]=b
    # also compare 0x04 write to the 0x84 read just before
