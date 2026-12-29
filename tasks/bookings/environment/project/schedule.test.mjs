import assert from 'node:assert/strict';
import {mkdtempSync, rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import test from 'node:test';
import {book, list} from './schedule.mjs';

test('books and lists a room in start order', t => {
  const dir = mkdtempSync(join(tmpdir(), 'bookings-'));
  t.after(() => rmSync(dir, {recursive: true}));
  const file = join(dir, 'log.jsonl');
  book(file, {id: 'b', room: '07', start: 60, end: 90});
  book(file, {id: 'a', room: '07', start: 0, end: 60});
  book(file, {id: 'c', room: '7', start: 0, end: 60});
  assert.deepEqual(list(file, '07').map(b => b.id), ['a', 'b']);
  assert.deepEqual(list(file, '8'), []);
});
