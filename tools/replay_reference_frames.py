"""Replay stored gameplay screenshots without injecting input."""
import argparse
import base64
from io import BytesIO
import json
import math
from pathlib import Path
import statistics
import sys
import time
from urllib.request import build_opener, ProxyHandler, Request

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
UPSTREAM = ROOT / 'vendor' / 'lumine2-upstream'
sys.path.insert(0, str(UPSTREAM / 'client'))
from lumine2_client.model.action_protocol import parse_output


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--url', required=True)
    ap.add_argument('--backend', choices=['sash', 'llama'], required=True)
    ap.add_argument('--mode', choices=['adaptive', 'instant', 'forced'], required=True)
    ap.add_argument('--reps', type=int, default=4)
    ap.add_argument('--max-tokens', type=int, default=160)
    ap.add_argument('--width', type=int, default=896, help='resize width; height follows 16:9')
    ap.add_argument('--instruction', default='Follow the current quest and interact with the relevant NPC when prompted.')
    args = ap.parse_args()
    if args.reps < 1 or args.max_tokens < 1 or (args.backend == 'sash' and args.mode == 'forced'):
        ap.error('invalid repetition, token limit, or backend/mode combination')
    opener = build_opener(ProxyHandler({}))
    def request(path, body=None):
        data = None if body is None else json.dumps(body).encode()
        req = Request(args.url.rstrip('/') + path, data=data, headers={'Content-Type': 'application/json'})
        with opener.open(req, timeout=90) as response:
            return json.load(response)
    health = request('/health')
    if args.backend == 'sash' and type(health.get('reasoning')) is not bool:
        raise RuntimeError('Expected official SASH /health; refusing to reset a different backend')
    if args.backend == 'sash' and args.mode == 'adaptive' and not health['reasoning']:
        raise RuntimeError('Adaptive replay requires a reasoning-enabled server')
    print(json.dumps({'backend': args.backend, 'mode': args.mode, 'reasoning': health.get('reasoning')}), flush=True)
    prompt = (UPSTREAM / 'server/sash/assets/default_prompt.txt').read_text(encoding='utf-8')
    prompt = prompt.replace('<thinking_mode>', 'Instant' if args.mode == 'instant' else 'Adaptive Thinking')
    prompt = prompt.replace('<instruction>', args.instruction)
    frames = []
    for name in ('genshin_wgc3.png', 'game_t1.png', 'game_t2.png', 'play_now.png'):
        with Image.open(ROOT / 'tmp' / name) as raw, BytesIO() as buf:
            raw.convert('RGB').resize((args.width, args.width * 9 // 16), Image.Resampling.BILINEAR).save(buf, 'JPEG', quality=82)
            frames.append((name, base64.b64encode(buf.getvalue()).decode(), buf.tell()))
    if args.backend == 'sash':
        request('/reset', {})
    rows = []
    for i, (name, frame, size) in enumerate(frames * args.reps):
        payload = {'model': 'Lumine2', 'max_tokens': args.max_tokens, 'stream': False,
                   'messages': [{'role': 'system', 'content': prompt}, {'role': 'user', 'content': [
                       {'type': 'image_url', 'image_url': {'url': 'data:image/jpeg;base64,' + frame}}]}]}
        if args.backend == 'sash':
            payload['action_only'] = args.mode == 'instant'
            payload['messages'][-1]['observation_index'] = i
        else:
            payload.update(temperature=0, stop=['<|im_end|>'], chat_template_kwargs={'enable_thinking': False})
            if args.mode == 'forced':
                payload['messages'].append({'role': 'assistant', 'content': '<|thought_start|>'})
                payload['chat_template_kwargs'].update(add_generation_prompt=False, continue_final_message=True)
        started = time.perf_counter()
        result = request('/v1/chat/completions', payload)
        ms = (time.perf_counter() - started) * 1000
        choice = result['choices'][0]
        text = choice['message']['content'] or ''
        if text.startswith('<think>') and '</think>' in text:
            scaffold, remainder = text.split('</think>', 1)
            if not scaffold[len('<think>'):].strip():
                text = remainder.lstrip()
        row = {'step': i, 'frame': name, 'jpeg_bytes': size, 'ms': round(ms, 2),
               'tokens': (result.get('usage') or {}).get('completion_tokens'), 'finish': choice.get('finish_reason')}
        try:
            thought, actions = parse_output(text)
            row.update(kind='thought' if thought else 'action',
                       empty=not any(any(mouse) or keys for mouse, keys in actions),
                       keys=sorted({key for _, keys in actions for key in keys}))
        except ValueError as exc:
            row.update(kind='invalid', error=str(exc))
        rows.append(row)
        print(json.dumps(row), flush=True)
    for kind in ('all', 'action', 'thought', 'invalid'):
        group = [r for r in rows if kind == 'all' or r['kind'] == kind]
        if group:
            times = sorted(r['ms'] for r in group)
            print(json.dumps({'group': kind, 'n': len(group), 'p50_ms': statistics.median(times),
                              'p95_ms': times[math.ceil(.95 * len(times)) - 1],
                              'empty': sum(r.get('empty', False) for r in group),
                              'invalid': sum(r['kind'] == 'invalid' for r in group)}))


if __name__ == '__main__':
    main()
