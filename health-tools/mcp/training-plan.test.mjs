import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { after, before, test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { Client } from '@modelcontextprotocol/sdk/client/index.js';
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js';

const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'training-plan-test-'));
const database = path.join(directory, 'fixture.sqlite');
const planFile = path.join(directory, 'plan.json');
const client = new Client({name:'training-plan-test', version:'1'});

before(async () => {
  const pool = [
    {slot:'Q1', kind:'quality', priority:1, km:10},
    {slot:'L1', kind:'long', priority:1, km:16},
    {slot:'E1', kind:'easy', priority:2, km:8}
  ];
  const weeks = [
    {week:1, from:'2020-11-23', to:'2020-11-29', pool},
    {week:2, from:'2020-12-07', to:'2020-12-13', pool}
  ];
  fs.writeFileSync(planFile, JSON.stringify({
    name:'Fixture', start_date:weeks[0].from, end_date:weeks[1].to, weeks
  }));
  const db = new DatabaseSync(database);
  try {
    db.exec(`
      CREATE TABLE daily(day TEXT PRIMARY KEY, run_km REAL, workout_km REAL,
        huawei_sleep_hrv_ms REAL, icu_hrv_ms REAL, huawei_rest_hr REAL, icu_rest_hr REAL,
        huawei_sleep_hr REAL, huawei_sleep_min REAL, icu_sleep_min REAL, huawei_sleep_score REAL,
        huawei_deep_sleep_min REAL, huawei_rem_sleep_min REAL, huawei_stress REAL,
        icu_ctl REAL, icu_atl REAL, huawei_run_level REAL, huawei_vo2max REAL);
      CREATE TABLE workouts(id TEXT PRIMARY KEY, day TEXT, local_start TEXT, sport TEXT,
        distance_m REAL, moving_s REAL, avg_hr REAL, training_load REAL);
      CREATE TABLE workout_structure(workout TEXT PRIMARY KEY, workout_type TEXT, structure_summary TEXT, fast_km REAL);
      INSERT INTO daily(day, run_km) VALUES ('2020-11-23',0), ('2020-11-24',8), ('2020-11-25',8), ('2020-11-26',16);
      INSERT INTO workouts(id, day, local_start, sport, distance_m) VALUES
        ('first', '2020-11-24', '2020-11-24T08:00', 'Run', 8000),
        ('second','2020-11-25', '2020-11-25T08:00', 'Run', 8000),
        ('third', '2020-11-26', '2020-11-26T08:00', 'Run', 16000);
      INSERT INTO workout_structure(workout, workout_type) VALUES
        ('first','interval'), ('second','tempo'), ('third','tempo');
    `);
  } finally {
    db.close();
  }
  await client.connect(new StdioClientTransport({
    command:process.execPath, args:[fileURLToPath(new URL('./server.mjs', import.meta.url))],
    env:{HEALTH_DATABASE:database, TRAINING_PLAN_FILE:planFile}, stderr:'pipe'
  }));
});

after(async () => {
  await client.close();
  for (const file of [planFile, database]) fs.rmSync(file, {force:true});
  fs.rmdirSync(directory);
});

async function call(name, args) {
  const response = await client.callTool({name, arguments:args});
  assert.ok(!response.isError, response.content[0]?.text);
  return JSON.parse(response.content[0].text);
}

function completed(week) {
  return week.pool.filter(slot => slot.status === 'completed')
    .map(slot => [slot.slot, slot.matched_workout.id]);
}

test('historical progress excludes later runs and includes the requested day', async () => {
  const monday = await call('training_plan', {date:'2020-11-23'});
  assert.equal(monday.active_week.completed_km, 0);
  assert.deepEqual(completed(monday.active_week), []);
  const tuesday = await call('training_plan', {date:'2020-11-24'});
  assert.equal(tuesday.active_week.completed_km, 8);
  assert.equal(tuesday.today_dispatch.action, 'done_today');
});

test('each run fills at most one slot, and short repeats leave the long run open', async () => {
  const tuesday = await call('training_plan', {date:'2020-11-24'});
  assert.deepEqual(completed(tuesday.active_week), [['Q1','first']]);
  const wednesday = await call('training_plan', {date:'2020-11-25'});
  assert.equal(wednesday.active_week.pool.find(slot => slot.slot === 'L1').status, 'pending');
  const thursday = await call('training_plan', {date:'2020-11-26'});
  assert.deepEqual(completed(thursday.active_week), [['Q1','first'],['L1','third'],['E1','second']]);
  assert.equal(thursday.active_week.completed_km, 32);
});

test('before, between and after scheduled weeks there is no active workout', async () => {
  for (const [date, status] of [
    ['2020-11-22','not_started'], ['2020-12-01','no_active_week'], ['2020-12-14','ended']
  ]) {
    const plan = await call('training_plan', {date, include_roadmap:true});
    assert.equal(plan.evaluation_date, date);
    assert.equal(plan.plan_status, status);
    assert.equal(plan.active_week, null);
    assert.equal(plan.today_dispatch, null);
    assert.equal(plan.roadmap_12_weeks.length, 2);
  }
  for (const [date, week] of [['2020-11-23',1], ['2020-11-29',1], ['2020-12-07',2], ['2020-12-13',2]]) {
    const plan = await call('training_plan', {date});
    assert.equal(plan.plan_status, 'active');
    assert.equal(plan.active_week.week, week);
  }
});

test('default queries and plan updates use the Shanghai calendar day even with an old archive', async () => {
  const shanghaiDate = new Intl.DateTimeFormat('sv-SE', {timeZone:'Asia/Shanghai'});
  const today = shanghaiDate.format(new Date());
  const plan = await call('training_plan', {});
  const update = await call('update_training_plan', {note:'fixture'});
  for (const result of [plan, update.recalculated]) {
    assert.equal(result.evaluation_date, today);
    assert.equal(result.plan_status, 'ended');
    assert.equal(result.active_week, null);
  }
});
