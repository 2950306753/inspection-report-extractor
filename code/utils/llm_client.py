# -*- coding: utf-8 -*-
"""
统一大模型调用层
================
作用：整个项目里所有调用大模型的地方，都必须走这个文件里的函数，
     不允许在别的地方直接写 API 调用。
好处：① 换厂商/换模型只需要改 config.py，业务代码零改动；
      ② 重试、超时、JSON 解析等通用逻辑只写一遍，全部调用共享。

设计说明（小白版）：
  我们把大模型想象成一个"随叫随到的云端顾问"。这个文件就是
  "打电话的总机"——你只管说需求（prompt），总机负责拨号、
  断线重拨、把对方的回答整理成你要的格式。
"""

import json
import time
import re
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Optional, Union

from openai import OpenAI

from code.config import LLM_CONFIG, EMBEDDING_CONFIG


# ------------------------------------------------------------
# 内部工具：创建一个 OpenAI 兼容客户端（懒加载，用的时候才建）
# ------------------------------------------------------------
_client: Optional[OpenAI] = None
_terminal_stop = threading.Event()
_terminal_reason = ""


class LLMTerminalError(RuntimeError):
    """额度或账号不可用；调用方必须停止本轮任务。"""


def _is_terminal_error(error: Exception) -> bool:
    status = getattr(error, "status_code", None)
    text = str(error).lower()
    markers = (
        "insufficient_quota", "setlimitexceeded", "freetieronly",
        "allocationquota", "quota exceeded", "quota_exceeded",
        "quota exhausted", "insufficient balance", "insufficient_balance",
        "credit balance", "billing_hard_limit", "payment required",
        "额度不足", "额度已用完", "余额不足", "欠费",
    )
    return status in (401, 402, 403) or any(marker in text for marker in markers)


def _get_client() -> OpenAI:
    """
    获取全局唯一的 API 客户端对象。
    "懒加载"：第一次用到时才创建，避免没配密钥时程序一启动就报错。
    """
    global _client
    if _client is None:
        if not LLM_CONFIG["api_key"]:
            # 给出明确的错误提示，告诉小白怎么配密钥
            raise RuntimeError(
                "未检测到 API 密钥！请先设置环境变量，例如：\n"
                '  setx LLM_API_KEY "你的密钥"\n'
                '  setx LLM_BASE_URL "https://api.deepseek.com/v1"\n'
                '  setx LLM_MODEL "deepseek-chat"\n'
                "设置完成后请关闭并重新打开终端再运行。"
            )
        _client = OpenAI(
            base_url=LLM_CONFIG["base_url"],
            api_key=LLM_CONFIG["api_key"],
            timeout=LLM_CONFIG["timeout"],
            max_retries=0,
        )
    return _client


def call_llm(prompt: str,
             system: str = "你是一个严谨的城市桥梁检测领域专家助手。",
             json_mode: bool = False,
             temperature: Optional[float] = None,
             max_tokens: Optional[int] = None) -> str:
    """
    统一的对话式大模型调用函数（全项目唯一的推理入口）。

    参数：
        prompt      —— 你给大模型的具体任务描述（用户消息）
        system      —— 系统角色设定（告诉它"你是谁、要守什么规矩"）
        json_mode   —— True 时要求模型必须输出合法 JSON（抽取任务用）
        temperature —— 创造性程度，0 最稳定；不传则用 config 里的默认值
        max_tokens  —— 最大输出长度；不传则用 config 里的默认值

    返回：
        模型回答的纯文本字符串

    失败处理：网络抖动、限流等临时故障会自动重试（次数在 config 里配）。
    """
    global _terminal_reason
    if _terminal_stop.is_set():
        raise LLMTerminalError(_terminal_reason)
    client = _get_client()
    retry_times = max(1, LLM_CONFIG["retry"])
    last_error: Optional[Exception] = None

    for attempt in range(1, retry_times + 1):
        if _terminal_stop.is_set():
            raise LLMTerminalError(_terminal_reason)
        try:
            # 组装请求参数
            kwargs = {
                "model": LLM_CONFIG["model"],
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": prompt},
                ],
                "temperature": LLM_CONFIG["temperature"] if temperature is None else temperature,
                "max_tokens": LLM_CONFIG["max_tokens"] if max_tokens is None else max_tokens,
            }
            # 注意：不传 response_format 强制 JSON 参数。
            # 实测发现带思考链的推理型模型（如 deepseek-v4-pro）对该参数支持不好，
            # 会导致 content 返回空（输出全跑进 reasoning_content）。
            # 我们的 prompt 模板里已写明"严格输出 JSON"，配合 extract_json 容错解析即可。
            response = client.chat.completions.create(**kwargs)
            choice = response.choices[0]
            if choice.finish_reason == "length":
                raise ValueError("模型输出达到长度上限，拒绝将截断结果视为成功")
            msg = choice.message
            content = msg.content
            # 注意：reasoning_content 是推理模型的"思考草稿"，不是最终答案，
            # 绝不能当答案返回（思考是中间过程，格式不稳定）。
            # 如果 content 为空而 reasoning 很长，说明 max_tokens 太小，
            # 草稿把额度吃完了——应调大 config 里的 max_tokens。
            if not content and getattr(msg, "reasoning_content", None):
                print("[llm_client] 警告：模型只返回了思考过程，答案被截断。"
                      "建议调大 LLM_MAX_TOKENS（推理模型的思考也占额度）")
            if not content or not content.strip():
                raise ValueError("模型未返回有效答案")
            return content.strip()

        except Exception as e:
            if isinstance(e, LLMTerminalError) or _is_terminal_error(e):
                _terminal_reason = f"模型额度或账号不可用，已停止后续调用：{e}"
                _terminal_stop.set()
                raise LLMTerminalError(_terminal_reason) from e
            last_error = e
            if attempt < retry_times:
                wait = 2 ** attempt
                print(f"[llm_client] 第{attempt}次调用失败：{e}，{wait}秒后重试…")
                if _terminal_stop.wait(wait):
                    raise LLMTerminalError(_terminal_reason)


    # 重试全部失败才报错，把最后一次的错误抛出去
    raise RuntimeError(f"大模型调用连续失败{retry_times}次，最后错误：{last_error}")


def extract_json(text: str) -> Union[dict, list]:
    """
    从模型回答中稳健地提取 JSON。
    模型有时会多嘴，在 JSON 前后加解释文字，或者包一层 ```json 代码块，
    这个函数负责把"真正的 JSON 部分"抠出来并解析成 Python 对象。
    """
    # 先去掉 markdown 代码块标记
    cleaned = re.sub(r"```(?:json)?", "", text).strip()

    # 尝试直接解析
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass

    # 直接解析失败：找出文本中第一个 { 或 [ 到最后一个 } 或 ] 之间的内容
    start_candidates = [i for i in (cleaned.find("{"), cleaned.find("[")) if i != -1]
    end_candidates = [cleaned.rfind("}"), cleaned.rfind("]")]
    if start_candidates and max(end_candidates) != -1:
        start = min(start_candidates)
        end = max(end_candidates) + 1
        try:
            return json.loads(cleaned[start:end])
        except json.JSONDecodeError:
            pass

    # 实在解析不出来，抛错并附上原文，方便排查
    raise ValueError(f"无法从模型回答中提取 JSON，原文前300字：\n{text[:300]}")


# ------------------------------------------------------------
# 向量嵌入：把文本变成一串数字（向量），语义相近的文本向量也相近
# ------------------------------------------------------------
def get_embeddings(texts: list) -> list:
    """
    把一批文本转成向量，返回向量列表（每个向量是一个 float 列表）。
    支持 config 里配置的两种 provider：
      "api"   —— 调在线嵌入接口
      "local" —— 本地 sentence-transformers 模型
    """
    provider = EMBEDDING_CONFIG["provider"]

    if provider == "local":
        # 本地模式：首次使用会自动下载模型（几百MB，只需一次）
        from sentence_transformers import SentenceTransformer
        global _local_model
        if "_local_model" not in globals():
            _local_model = SentenceTransformer(EMBEDDING_CONFIG["local_model"])
        vecs = _local_model.encode(texts, batch_size=EMBEDDING_CONFIG["batch_size"],
                                   normalize_embeddings=True)
        return [v.tolist() for v in vecs]

    # API 模式（默认）：OpenAI 兼容的 /embeddings 接口
    if not EMBEDDING_CONFIG["api_key"]:
        raise RuntimeError("嵌入接口未配置密钥，请设置 EMB_API_KEY 或 LLM_API_KEY")
    client = OpenAI(base_url=EMBEDDING_CONFIG["base_url"],
                    api_key=EMBEDDING_CONFIG["api_key"],
                    timeout=LLM_CONFIG["timeout"])

    batch = EMBEDDING_CONFIG["batch_size"]
    concurrency = EMBEDDING_CONFIG.get("concurrency", 1)

    # 把 texts 切成若干批，每批 batch 条
    batches = [(i, texts[i:i + batch]) for i in range(0, len(texts), batch)]

    def _call_one_batch(payload):
        """调一次 embedding，返回 (起始下标, 向量列表)。429 限流时指数退避重试"""
        start_idx, chunk = payload
        # 阿里 text-embedding-v4 单条上限 16000 字符：超长的截断（保留前 15000 留余量）
        # 空串会报"length should be [1, ...]"，所以兜底给一个空格
        chunk = [(t[:15000] if t else " ") for t in chunk]
        last_err = None
        for attempt in range(5):  # 最多重试 5 次
            try:
                resp = client.embeddings.create(model=EMBEDDING_CONFIG["model"], input=chunk)
                # 按返回的 index 排序，保证顺序和输入一一对应
                sorted_data = sorted(resp.data, key=lambda x: x.index)
                return start_idx, [d.embedding for d in sorted_data]
            except Exception as e:
                last_err = e
                err_str = str(e)
                # 下面这些都属于"服务端临时抖动"，睡一会儿重试大概率能成功：
                #   429 限流、500 内部错误、400 InternalError（批量后端抖一下）
                transient = (
                    "429" in err_str
                    or "limit_requests" in err_str.lower()
                    or "500" in err_str
                    or "interna" in err_str.lower()          # InternalError / internal error
                    or "batching backend" in err_str.lower() # 阿里批量后端报错
                )
                if transient:
                    wait = min(2 ** attempt * 2, 30)   # 2/4/8/16/30 秒
                    time.sleep(wait)
                    continue
                # 真正的硬错误（比如密钥错、参数错）不重试，直接抛出
                raise
        raise last_err

    # 并发调：默认 24 路（text-embedding-v4 没明示 QPS 上限，留点余量）
    if concurrency > 1 and len(batches) > 1:
        # 结果先按起始下标存到字典里，最后按顺序拼回去——保证返回顺序 == 输入顺序
        results_map = {}
        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            futures = [pool.submit(_call_one_batch, p) for p in batches]
            done_count = 0
            for fut in as_completed(futures):
                start_idx, vecs = fut.result()
                results_map[start_idx] = vecs
                done_count += 1
                # 每 200 批打印一次进度，免得屏幕被刷爆
                if done_count % 200 == 0 or done_count == len(batches):
                    print(f"  [embedding] 进度 {done_count}/{len(batches)} 批")
        # 按起始下标排序，把所有批次的向量按原顺序拼接
        result = []
        for start_idx, _ in batches:
            result.extend(results_map[start_idx])
        return result

    # 串行兜底（并发=1 或批次太少没必要开线程池）
    result = []
    for payload in batches:
        _, vecs = _call_one_batch(payload)
        result.extend(vecs)
    return result
