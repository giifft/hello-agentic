# hello-agentic

《How-Agentic：从零开始设计智能体》学习记录。

- 教程：<https://datawhalechina.github.io/how-agentic/zh/>
- 协议：CC BY-NC-SA 4.0

## 内容

| 路径 | 说明 |
| --- | --- |
| [`notes/how-agentic-notes.md`](./notes/how-agentic-notes.md) | 学习笔记：知识地图、六个判断、踩坑记录、感受 |
| [`mini_agent/agent.py`](./mini_agent/agent.py) | 自己实现的最小 Agent Loop（纯标准库，无需 API Key） |

## 跑一下

```bash
cd mini_agent && python3 agent.py
```

输出包含 7 轮完整运行轨迹，覆盖：参数校验失败后的自修复、结果未知时的幂等重发、上下文压缩触发。