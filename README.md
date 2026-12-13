# AttemptLedger

[![tests](https://github.com/EternalFlame3911/AttemptLedger/actions/workflows/tests.yml/badge.svg)](https://github.com/EternalFlame3911/AttemptLedger/actions/workflows/tests.yml)
**Python 3.12 · FastAPI · Pydantic · SQLite · pytest**

**交卷已写入数据库，但手机在收到响应前断网了。用户再点一次提交，会产生第二份成绩吗？**

这个可以在本机运行的后端示例用一张回执解决这个问题。客户端为每次正式交卷生成一个 `Idempotency-Key`。网络重试沿用这个键，服务端识别等价答案，返回第一次保存的结果。修改内容或换键重复交卷都会被拒绝。

![同一作答三次请求。首交 201，换序重试 200，修改答案 409，数据库保留一份回执。](docs/retry-flow.svg)

## 快速演示

克隆仓库后进入项目目录。使用 Python 3.12，在 Windows PowerShell 运行以下命令。无需模型密钥或外部数据库。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m ledger.demo
.\.venv\Scripts\python.exe -m pytest -q
```

<details>
<summary>macOS / Linux</summary>

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m ledger.demo
.venv/bin/python -m pytest -q
```

</details>

演示使用临时 SQLite 文件，通过 FastAPI 的测试客户端向应用发出请求，最后直接查询回执表。多选题中选项顺序不影响答案。

```text
['A', 'C'] 201 {'run_id': 'one', 'form': 'grid-v1', 'correct': True}
['C', 'A'] 200 {'run_id': 'one', 'form': 'grid-v1', 'correct': True}
['A', 'B'] 409 {'detail': 'Run or retry key already used for another submission'}
Stored receipts: 1
```

## 从哪里看实现

| 问题 | 设计与验证 |
| --- | --- |
| 怎么定义“同一次请求”？ | [输入校验](ledger/forms.py) 拒绝未知字段和重复选项，排序后对规范化内容计算 SHA-256。作答号和幂等键另行比较。 |
| 两个写入者同时到达怎么办？ | [事务](ledger/store.py) 在查重前执行 `BEGIN IMMEDIATE`。以作答号为回执主键，幂等键另加唯一约束。只有未命中时才执行本地评分。 |
| 什么时候算已交卷？ | 以回执是否存在为准。测试用 SQLite 触发器在插入后模拟故障，检查回滚后仍可重新提交。 |
| 能否切换模式绕过限制？ | [HTTP 层](ledger/api.py) 创建作答时绑定题目版本和模式。提示请求依据服务端已保存的状态，考试模式返回 403。 |
| 怎么验证重试和竞态？ | [接口测试](tests/test_api.py) 用线程屏障同时送入四次等价请求，断言一次 201、三次 200、仅一行记录。另测两个不同答案竞争时只有一个成功。[存储测试](tests/test_store.py) 核对评分调用次数和重启后重放。 |

## 手动请求

在已安装依赖的环境中运行 `python -m uvicorn ledger.api:app --host 127.0.0.1 --port 8080`，打开 [Swagger UI](http://127.0.0.1:8080/docs)。默认库位于 `var/attempts.db`，可用 `LEDGER_DB` 指定文件。

| 方法与路径 | 示例 | 返回行为 |
| --- | --- | --- |
| `PUT /runs/one` | `{"form":"grid-v1","mode":"study"}` | 返回公开题面。同一作答不可改绑为 `grid-v2` 或 `exam`。 |
| `POST /runs/one/hint` | 无请求体 | 仅未交卷的练习可以取提示。 |
| `POST /runs/one/finish` | 请求头 `Idempotency-Key: ticket-1`，请求体 `{"choices":["A","C"]}` | 首次写入 201，重放 200。响应头 `Idempotency-Replayed` 标记重放。 |

未知作答返回 404，提交冲突返回 409，输入校验失败返回 422。数据库繁忙时返回 503 和 `Retry-After`，客户端应保留原键和原请求再试。完整重做需创建新的作答号和幂等键。

## 工程取舍

SQLite 同时只允许一个写事务。这里的评分只是一次集合比较，可以在短事务内完成。若换成网络推理，长时间持有写锁会阻塞其他请求，可以改用持久化任务队列，将提交受理与异步评分分开，并对写回结果做唯一性校验。

本例只演示单机数据库中的写入一致性。四线程用例验证特定竞态，无法说明系统吞吐量。摘要用于比较内容，选项空间很小，摘要无法提供保密性。示例没有用户认证或多租户隔离，只应在本机使用。

## 项目背景

在四人学习应用项目中，我负责案例数据和 Python 后端交付。这里用两道自拟算术题重新实现其中的提交重试问题，保留可复现的测试和技术取舍。公开版本使用独立的接口、数据和提交历史。开发过程使用了 AI 编程辅助。
