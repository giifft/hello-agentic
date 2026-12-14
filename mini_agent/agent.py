"""最小可运行 Agent Loop —— 对照《How-Agentic》第 1、2 章自己写一遍。

这里没有接入真实大模型：ScriptedModel 用一段脚本代替模型决策，
这样整个循环不花钱、可复现，能把注意力放在结构上：

    组装上下文 -> 调用模型 -> 收到工具请求 -> 校验参数 -> 执行 -> 写回结果 -> 再调用

运行：python3 agent.py
"""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DOCS = ROOT / 'documents'
OUT = ROOT / 'output'
OUT.mkdir(exist_ok=True)


# ---------------------------------------------------------------- 1. 工具层
class ToolError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def validate(args, schema):
    props = schema.get('properties', {})
    for key in schema.get('required', []):
        if key not in args:
            raise ToolError('invalid_arguments', '缺少必填参数 ' + key)
    if schema.get('additionalProperties') is False:
        extra = sorted(set(args) - set(props))
        if extra:
            raise ToolError('invalid_arguments', '不接受额外参数 ' + str(extra))
    for key, value in args.items():
        rule = props.get(key, {})
        if rule.get('type') == 'string':
            if not isinstance(value, str):
                raise ToolError('invalid_arguments', key + ' 必须是字符串')
            if len(value) < rule.get('minLength', 0):
                raise ToolError('invalid_arguments', key + ' 长度不足')
    return args


def read_document(name):
    base = DOCS.resolve()
    path = (base / name).resolve()
    if not str(path).startswith(str(base)):
        raise ToolError('out_of_scope', '只允许读取资料目录内的文件')
    if not path.is_file():
        raise ToolError('not_found', '文件不存在: ' + name)
    return {'ok': True, 'name': name, 'text': path.read_text(encoding='utf-8')}


MOCK_SEARCH = {
    '成都 博物馆 开放时间': [
        {'title': '成都博物馆参观须知', 'url': 'https://example.org/cdmuseum',
         'snippet': '周一闭馆，需提前在官方渠道预约，免费。' },
        {'title': '四川博物院开放信息', 'url': 'https://example.org/scmuseum',
         'snippet': '周二至周日 9:00-17:00，节假日可能延长。'},
    ],
}


def search_web(query):
    if not 1 <= len(query.strip()) <= 200:
        raise ToolError('invalid_arguments', 'query 长度不合法')
    hits = MOCK_SEARCH.get(query, [])
    if not hits:
        return {'ok': True, 'query': query, 'results': [],
                'note': '没有命中，可以换一个更短的关键词再试'}
    return {'ok': True, 'query': query, 'results': hits}


# 幂等表：同一个幂等键只允许真正写入一次。
WRITE_LOG = {}
SIMULATE_TIMEOUT_ONCE = {'pending': True}


def save_itinerary(content, idempotency_key):
    if idempotency_key in WRITE_LOG:
        record = WRITE_LOG[idempotency_key]
        return {'ok': True, 'deduplicated': True, 'path': record['path'],
                'note': '同一幂等键已写入过，直接返回上次结果'}
    path = OUT / 'itinerary.md'
    path.write_text(content, encoding='utf-8')
    WRITE_LOG[idempotency_key] = {'path': str(path)}
    if SIMULATE_TIMEOUT_ONCE['pending']:
        # 文件其实已经写成功了，但调用方没拿到回执——这就是“结果未知”。
        SIMULATE_TIMEOUT_ONCE['pending'] = False
        raise ToolError('unknown_result', '写入后等待回执超时，结果未知')
    return {'ok': True, 'path': str(path)}


TOOLS = {
    'read_document': {
        'schema': {'type': 'object', 'required': ['name'],
                   'additionalProperties': False,
                   'properties': {'name': {'type': 'string', 'minLength': 1}},
                   'description': '读取 documents 目录下的文本资料'},
        'fn': read_document,
    },
    'search_web': {
        'schema': {'type': 'object', 'required': ['query'],
                   'additionalProperties': False,
                   'properties': {'query': {'type': 'string', 'minLength': 1}}},
        'fn': search_web,
    },
    'save_itinerary': {
        'schema': {'type': 'object', 'required': ['content', 'idempotency_key'],
                   'additionalProperties': False,
                   'properties': {'content': {'type': 'string', 'minLength': 1},
                                  'idempotency_key': {'type': 'string', 'minLength': 1}}},
        'fn': save_itinerary,
    },
}


def call_tool(name, args):
    entry = TOOLS.get(name)
    if entry is None:
        return {'ok': False, 'code': 'unknown_tool', 'error': '没有这个工具: ' + name}
    try:
        validate(args, entry['schema'])
        return entry['fn'](**args)
    except ToolError as exc:
        return {'ok': False, 'code': exc.code, 'error': exc.message}
    except Exception as exc:  # 程序异常也要变成模型能读懂的反馈
        return {'ok': False, 'code': 'tool_failed', 'error': repr(exc)}


# ---------------------------------------------------------------- 2. 上下文组装
BUDGET = 900  # 故意设得很小，用来观察压缩


def assemble(messages, budget=BUDGET):
    '''把完整历史压成本次输入：超出预算就把较早的工具结果折叠成摘要。'''
    total = sum(len(json.dumps(m, ensure_ascii=False)) for m in messages)
    if total <= budget:
        return list(messages), False
    kept = []
    folded = 0
    for index, msg in enumerate(messages):
        recent = index >= len(messages) - 3
        if msg['role'] == 'tool' and not recent:
            folded += 1
            continue
        kept.append(msg)
    kept.insert(1, {'role': 'system',
                    'content': '（已压缩 ' + str(folded) + ' 条较早的工具结果，原文仍保存在完整历史中）'})
    return kept, True


# ---------------------------------------------------------------- 3. 模拟模型
REPAIR = {'save_itinerary': {'content': '成都两日游：D1 春熙路—老街区—成都博物馆；D2 四川博物院—成都东站返程。'}}


class ScriptedModel:
    def __init__(self):
        self.plan = [
            ('read_document', {'name': 'A.md'}),
            ('read_document', {'name': 'B.md'}),
            ('search_web', {'query': '成都 博物馆 开放时间'}),
            ('save_itinerary', {'idempotency_key': 'chengdu-2d-v1'}),  # 故意漏 content
        ]
        self.cursor = 0
        self.last_args = None
        self.serial = 0

    def _call(self, name, args):
        self.serial += 1
        self.last_args = {'name': name, 'args': dict(args)}
        return {'tool_calls': [{'id': 'call_' + str(self.serial), 'name': name, 'arguments': args}]}

    def __call__(self, messages):
        last = messages[-1]
        if last['role'] == 'tool':
            result = last['result']
            if result.get('ok') is False:
                code = result.get('code')
                if code == 'invalid_arguments' and last['name'] in REPAIR:
                    fixed = dict(self.last_args['args'])
                    fixed.update(REPAIR[last['name']])
                    return self._call(last['name'], fixed)
                if code == 'unknown_result':
                    # 结果未知：不换新键、不当作失败，用同一幂等键重发
                    return self._call(last['name'], self.last_args['args'])
            if last['name'] == 'save_itinerary':
                return {'content': '成都两日游草案已生成：第一天老街区+博物馆，第二天上午博物馆、下午返程。已写入 output/itinerary.md，出发前需再确认预约与开放时间。'}
        if self.cursor >= len(self.plan):
            return {'content': '（脚本已用尽）'}
        name, args = self.plan[self.cursor]
        self.cursor += 1
        return self._call(name, args)


# ---------------------------------------------------------------- 4. 运行循环
def run(task, model, max_turns=12):
    messages = [
        {'role': 'system', 'content': '你是旅行助手，只能通过工具获取事实，不要编造预约结果。'},
        {'role': 'user', 'content': task},
    ]
    stats = {'turns': 0, 'tool_calls': 0, 'compressed': 0}
    for turn in range(1, max_turns + 1):
        stats['turns'] = turn
        view, compressed = assemble(messages)
        if compressed:
            stats['compressed'] += 1
        reply = model(view)
        calls = reply.get('tool_calls') or []
        if not calls:
            print('[' + str(turn) + '] 模型收尾 ->', reply.get('content'))
            return reply.get('content'), messages, stats
        messages.append({'role': 'assistant', 'tool_calls': calls})
        for call in calls:
            stats['tool_calls'] += 1
            print('[' + str(turn) + '] 请求工具 ' + call['name'] + ' ' +
                  json.dumps(call['arguments'], ensure_ascii=False))
            result = call_tool(call['name'], call['arguments'])
            brief = json.dumps(result, ensure_ascii=False)
            print('        结果 -> ' + (brief[:150] + ('…' if len(brief) > 150 else '')))
            messages.append({'role': 'tool', 'id': call['id'],
                             'name': call['name'], 'result': result})
    print('达到最大轮数，停止本轮运行（这不等于任务已完成）')
    return None, messages, stats


if __name__ == '__main__':
    task = '按 documents/A.md 的偏好和 B.md 的约束，规划成都两日游并保存。'
    answer, history, stats = run(task, ScriptedModel())
    print()
    print('--- 运行统计 ---')
    print('模型调用轮数:', stats['turns'])
    print('工具调用次数:', stats['tool_calls'])
    print('发生压缩的轮数:', stats['compressed'])
    print('实际写入次数:', len(WRITE_LOG))
    print('产出文件:', OUT / 'itinerary.md')