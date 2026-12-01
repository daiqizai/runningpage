"""Regression checks for clock cutoffs, retried records, and late cross-source matches."""
import datetime as dt
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/'work/health-integration'))
from archive_db import SCHEMA,ZONE,dump
from native_details import enrich
import live_store as store
from intervals_delta import resources
from huawei_delta import groups
from sync import already_current,run,exclusive_run


class IncrementalTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder=Path(self.temp.name)
        self.path=self.folder/'test.sqlite'
        self.db=sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.executescript(SCHEMA)
        self.db.execute("INSERT INTO info VALUES('huawei_snapshot','2026-11-01T08:00:00+08:00')")
        enrich(self.db)
        store.initialize(self.db)
        self.t=int(dt.datetime(2026,11,1,8,tzinfo=ZONE).timestamp()*1000)
        self.hw=dict(startTime=self.t,endTime=self.t+300000,deviceCode=1,recordId='large-native-id',version=100,
                    totalTime=300000,totalDistance=1000,sportType=4,attribute='HW_EXT_TRACK_DETAIL@istp=h-r;k=1;v=140;',
                    partTimeMap={'1.0':300})
        self.rr=dict(startTime=self.t,endTime=self.t,deviceCode=1,recordId='hrv',version=100,
                     samplePoints=[dict(key='HEART_RATE_VARIABILITY',value='{"heartRateVariabilityRMSSD":70}'),
                                   dict(key='BLOOD_OXYGEN_SATURATION',value='{"avgSaturation":98.0}'),
                                   dict(key='VO2MAX',value='{"vo2Max":56}')])
        self.icu=dict(id='i77',start_date_local='2026-11-01T08:00:00',start_date='2026-11-01T00:00:00Z',
                      type='Run',source='HUAWEI',distance=1000,elapsed_time=300,moving_time=300,icu_athlete_id='test')

    def batch(self,deleted=None):
        rows=[
          dict(job='workouts',path='/dataQuery/path/getMotionPathByVersion',params={'version':1},response={'detailInfos':[self.hw]}),
          dict(job='type/500044',path='/dataQuery/health/getHealthDataByVersion',params={'type':500044,'version':1},
               response={'detailInfos':[self.rr], 'deleteInfos':deleted or [], 'currentVersion':200}),
          dict(done=True,cursors={'workouts':[100,None]},account='test',calls=2,window_start='2026-11-01')]
        file=self.folder/'batch.jsonl'
        file.write_text('\n'.join(map(dump,rows)),encoding='utf8')
        return file

    def transaction(self,icu=None,deleted=None,rollback=False):
        db=self.db;db.execute('BEGIN')
        db.execute('DELETE FROM sync_changed_records')
        old=db.execute('SELECT coalesce(max(id),0) FROM huawei_calls').fetchone()[0]
        store.apply_huawei(db,self.batch(deleted))
        if icu is not None:
            (self.folder/'activities.json').write_text(dump(icu),encoding='utf8')
            (self.folder/'wellness.json').write_text('[]',encoding='utf8')
            store.apply_intervals(db,self.folder,dict(account='test',calls=3,files=[]),'2026-11-23')
        store.refresh_views(db,old)
        if rollback:db.rollback()
        else:db.commit()

    def value(self,sql):
        return self.db.execute(sql).fetchone()[0]

    def test_late_match_retries_tombstones_and_rollback(self):
        self.transaction([])
        self.assertEqual(self.value('SELECT count(*) FROM workouts'),1)
        self.assertTrue(self.value('SELECT workout FROM huawei_track_points').startswith('hw-'))
        self.transaction([self.icu])
        self.transaction([self.icu])
        self.assertEqual(self.value('SELECT count(*) FROM workouts'),1)
        self.assertEqual(self.value('SELECT workout FROM huawei_track_points'),'i77')
        self.assertEqual(self.value('SELECT count(*) FROM huawei_track_points'),1)
        self.assertEqual(self.value('SELECT count(*) FROM huawei_sample_points'),3)
        self.assertEqual(self.value("SELECT value_number FROM huawei_sample_points WHERE key='BLOOD_OXYGEN_SATURATION'"),98.0)
        self.assertEqual(self.value("SELECT huawei_vo2max FROM daily WHERE day='2026-11-01'"),56.0)
        self.assertEqual(self.value('SELECT count(*) FROM huawei_calls'),2)
        self.rr['version']=110
        self.rr['samplePoints'][0]['value']='{"heartRateVariabilityRMSSD":88}'
        self.transaction([self.icu],rollback=True)
        self.assertEqual(self.value("SELECT value_number FROM huawei_sample_points WHERE key='HEART_RATE_VARIABILITY'"),70)
        self.transaction([self.icu])
        self.assertEqual(self.value("SELECT value_number FROM huawei_sample_points WHERE key='HEART_RATE_VARIABILITY'"),88)
        self.transaction([],deleted=[{'recordId':'hrv','deviceCode':1,'version':120}])
        self.assertEqual(self.value('SELECT count(*) FROM huawei_sample_points'),0)
        self.assertEqual(self.value('SELECT count(*) FROM live_intervals_activities'),0)
        self.assertEqual(self.value('SELECT count(*) FROM intervals_activities'),1)
        self.assertTrue(self.value('SELECT workout FROM huawei_track_points').startswith('hw-'))
        self.rr['version']=121
        self.transaction([self.icu])
        self.assertEqual(self.value('SELECT count(*) FROM huawei_sample_points'),3)
        self.assertEqual(self.db.execute('PRAGMA foreign_key_check').fetchall(),[])

    def test_resource_and_schedule_boundaries(self):
        known=dict(detail='ok',original='ok',streams='ok')
        self.assertEqual(resources(self.icu,self.icu,known,False),[])
        self.assertEqual(resources(dict(self.icu,name='edited'),self.icu,known,False),['detail'])
        self.assertEqual(len(resources(dict(self.icu,analyzed='new'),self.icu,known,False)),3)
        days={dt.date(2026,11,1)+dt.timedelta(days=n) for n in [0,1,2,4,5,6,7,8,9,10,11]}
        windows=list(groups(days,7))
        self.assertEqual(sum((b-a).days+1 for a,b in windows),len(days))
        self.assertTrue(all((b-a).days<7 for a,b in windows))
        stamp='2026-11-22T22:31:00+08:00'
        self.db.executemany('INSERT INTO sync_sources VALUES(?,?,?,?)',[(k,stamp,'test','{}') for k in ('huawei','intervals')])
        self.db.execute("INSERT INTO sync_runs(started,finished,status) VALUES(?,?,'ok')",(stamp,stamp))
        self.db.commit()
        self.assertTrue(already_current(self.path,dt.datetime.fromisoformat('2026-11-23T10:00:00+08:00')))
        self.assertFalse(already_current(self.path,dt.datetime.fromisoformat('2026-11-23T22:30:00+08:00')))

    def test_one_source_fails_and_concurrent_run_is_excluded(self):
        self.transaction([self.icu])
        def changed_index(dbpath,stage,until,last,expected):
            self.assertEqual(expected,'test')
            (stage/'activities.json').write_text(dump([dict(self.icu,name='corrected')]),encoding='utf8')
            (stage/'wellness.json').write_text('[]',encoding='utf8')
            return dict(account=expected,calls=3,files=[])
        with patch('sync.huawei_batch',side_effect=RuntimeError('session expired')),patch('intervals_delta.collect',side_effect=changed_index):
            result=run(self.path,'both')
        self.assertEqual(result['status'],'partial')
        self.assertIn('huawei',result['errors'])
        self.assertEqual(self.value('SELECT name FROM workouts'),'corrected')
        self.assertEqual(self.value('SELECT count(*) FROM sync_sources WHERE source="huawei"'),0)
        self.assertEqual(self.value('SELECT count(*) FROM sync_sources WHERE source="intervals"'),1)
        with patch.dict(os.environ,{'LOCALAPPDATA':str(self.folder)}):
            with exclusive_run(self.path) as owner:
                self.assertTrue(owner)
                with exclusive_run(self.path) as second:self.assertFalse(second)

    def test_workout_structure_detects_disguised_intervals(self):
        from workout_structure import analyze_stream
        # 5min warmup @ 2.8m/s + 3 x (5min @ 4.10m/s + 2min @ 2.5m/s) + 3min cooldown @ 2.8m/s
        v = [2.8]*300 + ([4.10]*300 + [2.5]*120)*3 + [2.8]*180
        t = list(range(len(v)))
        hr = [140]*300 + ([172]*300 + [142]*120)*3 + [138]*180
        res = analyze_stream(t, v, hr, [], sum(v)/1000.0, len(v))
        self.assertEqual(res['workout_type'], 'interval')
        self.assertEqual(res['rep_count'], 3)
        self.assertTrue(all(1150 <= b['distance_m'] <= 1300 for b in res['bouts']))


if __name__=='__main__':unittest.main()
