#!/usr/bin/env python3
"""Print a harness run for grading: tool calls, the assistant's text, files written.

    python3 tests/harness/summary.py <run-dir>

Reads <run-dir>/transcript.jsonl as written by run.sh: pi and omp emit an
`agent_end` event holding every message; opencode emits one event per part.
"""
import json
import os
import sys


def pi_messages(events):
    for e in events:
        if e.get('type') != 'agent_end':
            continue
        for m in e.get('messages', []):
            if m.get('role') != 'assistant':
                continue
            for part in m.get('content', []):
                if part.get('type') == 'text' and part['text'].strip():
                    yield 'text', part['text']
                elif part.get('type') == 'toolCall':
                    yield 'tool', f"{part.get('name')} {json.dumps(part.get('arguments'))[:300]}"


def opencode_messages(events):
    for e in events:
        part = e.get('part') or {}
        if e.get('type') == 'text' and part.get('text', '').strip():
            yield 'text', part['text']
        elif e.get('type') == 'tool_use':
            state = part.get('state') or {}
            yield 'tool', f"{part.get('tool')} {json.dumps(state.get('input'))[:300]}"


def main(run):
    events = []
    with open(os.path.join(run, 'transcript.jsonl')) as f:
        for line in f:
            try:
                events.append(json.loads(line))
            except ValueError:
                pass
    pi_like = any(e.get('type') == 'agent_end' for e in events)
    for kind, body in (pi_messages if pi_like else opencode_messages)(events):
        print(f'[{kind}] {body}' if kind == 'tool' else f'[text]\n{body}\n')
    work = os.path.join(run, 'work')
    print('[files]')
    for root, dirs, files in os.walk(work):
        dirs[:] = [d for d in dirs if d != '.git']
        for name in sorted(files):
            p = os.path.join(root, name)
            print(f'  {os.path.relpath(p, work)} {oct(os.stat(p).st_mode & 0o777)}')


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
