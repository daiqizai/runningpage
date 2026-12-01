"""Rebuild a verified archive from the completed backfill, then publish the checked files locally."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time


def fingerprint(path):
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()


def main():
    ap=argparse.ArgumentParser()
    for x in ('raw','base','icu','snapshot','out','session','repo'):
        ap.add_argument('--'+x,type=Path,required=True)
    args=ap.parse_args()
    tools=Path(__file__).resolve().parent
    while True:
        with sqlite3.connect(f'file:{args.raw}?mode=ro',uri=True) as db:
            cfg=dict(db.execute('SELECT * FROM config'))
        if cfg.get('halt'):raise SystemExit('Huawei API halted: '+cfg['halt'])
        if cfg.get('early_calendar_done'):break
        time.sleep(6)
    subprocess.run([sys.executable,str(tools/'first_window.py'),'--repo',str(args.repo),'--session',str(args.session),
                    '--cache',str(args.raw)],check=True)
    with tempfile.TemporaryDirectory(dir=args.raw.parent,prefix='publish-') as work:
        tmp=Path(work); staged=tmp/'health.sqlite'
        shutil.copyfile(args.base,staged)
        result=subprocess.run([sys.executable,str(tools/'build.py'),'finish','--db',str(staged),'--out',str(tmp),
                '--raw',str(args.raw),'--icu',str(args.icu),'--snapshot',str(args.snapshot)],check=True,capture_output=True)
        report=json.loads(result.stdout)
        print('Verified final counts:',json.dumps(report['sums']),flush=True)
        target=args.out.resolve()
        target.mkdir(parents=True,exist_ok=True)
        filenames=('workouts.csv','daily.csv','huawei-coverage.csv','coverage.txt','health.sqlite')
        # Stage on the target volume and verify the byte stream before replacing any published file.
        with tempfile.TemporaryDirectory(dir=target,prefix='.publish-') as publish:
            local=Path(publish)
            changed=[]
            for name in filenames:
                source=tmp/name
                sha=fingerprint(source)
                if (target/name).exists() and fingerprint(target/name)==sha:continue
                shutil.copyfile(source,local/name)
                if fingerprint(local/name)!=sha:raise RuntimeError('Publish checksum mismatch: '+name)
                changed.append(name)
            for name in changed:
                for attempt in range(12):
                    try:
                        os.replace(local/name,target/name)
                        break
                    except PermissionError:
                        if attempt==11:raise
                        time.sleep(5)
        with sqlite3.connect('file:'+str(target/'health.sqlite')+'?mode=ro',uri=True) as db:
            # The native build passed integrity_check and the Windows copy matched its SHA-256.
            assert db.execute('SELECT count(*) FROM workouts').fetchone()[0]==report['sums']['workouts'][0]
            assert dict(db.execute('SELECT * FROM info')).get('huawei_early_calendar_done')=='1'
            print('Final published audit:',db.execute('SELECT min(successful_days),max(requested_days),count(*) FROM huawei_calendar_coverage').fetchone(),flush=True)
        print('Published',target/'health.sqlite',(target/'health.sqlite').stat().st_size,flush=True)


if __name__=='__main__':main()
