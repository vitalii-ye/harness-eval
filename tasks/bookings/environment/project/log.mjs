import {appendFileSync, closeSync, openSync, readFileSync, unlinkSync} from 'node:fs';

export function read(file) {
  let text;
  try {
    text = readFileSync(file, 'utf8');
  } catch (error) {
    if (error.code === 'ENOENT') return [];
    throw error;
  }
  return text.split('\n').filter(Boolean).map(line => JSON.parse(line));
}

export function append(file, event) {
  appendFileSync(file, JSON.stringify(event) + '\n');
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
  const result = action();
  unlinkSync(lock);
  return result;
}
