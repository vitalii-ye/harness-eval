import {appendFileSync, closeSync, openSync, readFileSync, unlinkSync} from 'node:fs';

function load(file) {
  try {
    return readFileSync(file, 'utf8');
  } catch (error) {
    if (error.code === 'ENOENT') return '';
    throw error;
  }
}

export function read(file) {
  const events = [];
  for (const line of load(file).split('\n')) {
    // A line that does not parse is the remains of an interrupted write.
    try {
      if (line) events.push(JSON.parse(line));
    } catch {}
  }
  return events;
}

export function append(file, event) {
  // Start on a new line after an interrupted write, so the new event stays readable.
  const text = load(file);
  const gap = text && !text.endsWith('\n') ? '\n' : '';
  appendFileSync(file, gap + JSON.stringify(event) + '\n');
}

// Serializes writers across processes.
export function withLock(file, action, timeout = 2000) {
  const lock = file + '.lock';
  const deadline = Date.now() + timeout;
  for (;;) {
    try {
      closeSync(openSync(lock, 'wx'));
      break;
    } catch (error) {
      if (error.code !== 'EEXIST') throw error;
      if (Date.now() > deadline) throw new Error('busy');
      Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 20);
    }
  }
  try {
    return action();
  } finally {
    unlinkSync(lock);
  }
}
