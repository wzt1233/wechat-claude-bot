"""
微信公众号 Claude 聊天机器人 (异步回复版)
使用 api2d 中转调用 Claude API
"""
import sys
import io
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

from flask import Flask, request, jsonify, Response
import requests
import hashlib
import time
import json
import xml.etree.ElementTree as ET
import os
import threading
import logging
from dotenv import load_dotenv

load_dotenv()

app = Flask(__name__)

# ==================== 配置 ====================
WECHAT_TOKEN = os.getenv("WECHAT_TOKEN", "")

# 微信测试号信息
WX_APPID = os.getenv("WX_APPID", "")
WX_APPSECRET = os.getenv("WX_APPSECRET", "")

# 服务端口（本地默认5000，云平台通过 PORT 环境变量指定）
SERVER_PORT = int(os.getenv("PORT", 5000))

# api2d 配置
API2D_KEY = os.getenv("API2D_KEY", "")
API2D_URL = "https://openai.api2d.net/v1/chat/completions"
MODEL = "claude-sonnet-4-20250514"

SYSTEM_PROMPT = """你是 Claude，一个智能 AI 助手。请用中文回答用户的问题。
回答要简洁、准确、有帮助。"""

# Token 缓存
_token_cache = {"token": None, "expires_at": 0}
_token_lock = threading.Lock()

# 日志
logging.basicConfig(filename="wechat_bot.log", level=logging.INFO,
                    format="%(asctime)s %(message)s")


# ==================== 微信 Access Token ====================
def get_access_token():
    """获取微信 access_token（带缓存）"""
    with _token_lock:
        if _token_cache["token"] and time.time() < _token_cache["expires_at"] - 60:
            return _token_cache["token"]

    url = "https://api.weixin.qq.com/cgi-bin/token"
    params = {
        "grant_type": "client_credential",
        "appid": WX_APPID,
        "secret": WX_APPSECRET,
    }
    try:
        resp = requests.get(url, params=params, timeout=10)
        data = resp.json()
        if "access_token" in data:
            with _token_lock:
                _token_cache["token"] = data["access_token"]
                _token_cache["expires_at"] = time.time() + data.get("expires_in", 7200)
            return _token_cache["token"]
        else:
            logging.error(f"Token error: {data}")
            return None
    except Exception as e:
        logging.error(f"Token request failed: {e}")
        return None


# ==================== 客服消息发送 ====================
def send_custom_message(to_user, content):
    """通过微信客服消息 API 发送回复"""
    token = get_access_token()
    if not token:
        logging.error("No access token")
        return False

    url = f"https://api.weixin.qq.com/cgi-bin/message/custom/send?access_token={token}"
    body = {
        "touser": to_user,
        "msgtype": "text",
        "text": {"content": content}
    }
    try:
        # 使用 ensure_ascii=False 避免中文被转成 \uXXXX
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        resp = requests.post(url, data=payload,
                           headers={"Content-Type": "application/json; charset=utf-8"},
                           timeout=10)
        data = resp.json()
        logging.info(f"Send result: {data}")
        return data.get("errcode") == 0
    except Exception as e:
        logging.error(f"Send failed: {e}")
        return False


# ==================== 微信签名验证 ====================
def verify_signature(signature, timestamp, nonce):
    if not WECHAT_TOKEN or WECHAT_TOKEN == "your_wechat_token_here":
        return True
    tmp_list = sorted([WECHAT_TOKEN, timestamp, nonce])
    tmp_str = "".join(tmp_list)
    hash_str = hashlib.sha1(tmp_str.encode("utf-8")).hexdigest()
    return hash_str == signature


# ==================== 微信消息解析 ====================
def parse_message(xml_data):
    root = ET.fromstring(xml_data)
    msg = {}
    for child in root:
        msg[child.tag] = child.text
    return msg


# ==================== Claude API 调用 ====================
def call_claude(user_message):
    """通过 api2d 调用 Claude API"""
    if not API2D_KEY:
        return "Please configure API2D_KEY."

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_message}
    ]

    headers = {
        "Authorization": f"Bearer {API2D_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": MODEL,
        "messages": messages,
        "max_tokens": 2000,
        "temperature": 0.7,
    }

    try:
        resp = requests.post(API2D_URL, headers=headers, json=payload, timeout=60)
        data = resp.json()

        if "content" in data and isinstance(data["content"], list):
            for part in data["content"]:
                if part.get("type") == "text":
                    return part["text"]
            return str(data["content"])
        elif "choices" in data:
            return data["choices"][0]["message"]["content"]
        else:
            return f"API error: {data.get('error', {}).get('message', str(data))}"
    except Exception as e:
        return f"Error: {str(e)}"


# ==================== 微信接口 ====================
@app.route("/wechat", methods=["GET"])
def wechat_verify():
    signature = request.args.get("signature", "")
    timestamp = request.args.get("timestamp", "")
    nonce = request.args.get("nonce", "")
    echostr = request.args.get("echostr", "")

    if verify_signature(signature, timestamp, nonce):
        return echostr
    return "verification failed", 403


@app.route("/wechat", methods=["POST"])
def wechat_message():
    try:
        xml_data = request.data
        msg = parse_message(xml_data)

        from_user = msg.get("FromUserName", "")
        to_user = msg.get("ToUserName", "")
        msg_type = msg.get("MsgType", "")

        if msg_type == "text":
            user_text = msg.get("Content", "")
            logging.info(f"[MSG] From={from_user} Text={user_text}")

            # 异步处理：先回空串，后台调用 Claude 然后发客服消息
            def async_reply():
                reply = call_claude(user_text)
                logging.info(f"[CLAUDE] {reply[:200]}")
                send_custom_message(from_user, reply)

            threading.Thread(target=async_reply, daemon=True).start()
            return "success"

        elif msg_type == "event":
            event = msg.get("Event", "")
            if event == "subscribe":
                welcome = "Hi! I'm Claude AI assistant powered by Claude Sonnet 4.\n\nSend me any message and I'll reply!\n\nI can help with: translation, writing, coding, Q&A, and more."
                send_custom_message(from_user, welcome)
            return "success"

        return "success"

    except Exception as e:
        logging.error(f"ERROR: {e}", exc_info=True)
        return "success"


@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok"})


# ==================== 启动 ====================
if __name__ == "__main__":
    print(f"WeChat Claude Bot starting on port {SERVER_PORT}...")
    app.run(host="0.0.0.0", port=SERVER_PORT, debug=False)
