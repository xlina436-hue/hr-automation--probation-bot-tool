"""
钉钉 API 工具模块
功能：获取 AccessToken、通过工号查询 UserID、发送工作通知
"""
import requests
import json
import os
import time
from config import DINGTALK_APP_KEY, DINGTALK_APP_SECRET, DINGTALK_AGENT_ID

# 本地缓存文件路径
TOKEN_CACHE_FILE = "dingtalk_token_cache.json"
USERID_MAP_CACHE_FILE = "dingtalk_userid_map_cache.json"

# UserID 映射缓存有效期（秒），默认 12 小时刷新一次
USERID_MAP_CACHE_TTL = 12 * 3600


# ─── AccessToken ──────────────────────────────────────────────────────────────

def get_access_token() -> str:
    """
    获取钉钉 AccessToken，自动利用本地缓存（token 有效期约 7200 秒）
    """
    # 读取缓存
    if os.path.exists(TOKEN_CACHE_FILE):
        try:
            with open(TOKEN_CACHE_FILE, "r") as f:
                cache = json.load(f)
            if time.time() < cache.get("expires_at", 0) - 60:
                return cache["access_token"]
        except Exception:
            pass

    # 重新获取
    url = "https://oapi.dingtalk.com/gettoken"
    resp = requests.get(url, params={"appkey": DINGTALK_APP_KEY, "appsecret": DINGTALK_APP_SECRET}, timeout=10)
    data = resp.json()

    if data.get("errcode") != 0:
        raise Exception(f"获取 AccessToken 失败：{data.get('errmsg', data)}")

    token = data["access_token"]
    expires_in = data.get("expires_in", 7200)

    with open(TOKEN_CACHE_FILE, "w") as f:
        json.dump({"access_token": token, "expires_at": time.time() + expires_in}, f)

    return token


# ─── 工号 → UserID 映射 ────────────────────────────────────────────────────────

def _get_all_dept_ids(access_token: str) -> list:
    """递归获取公司所有部门 ID"""
    all_ids = []
    queue = [1]  # 从根部门开始

    while queue:
        parent_id = queue.pop(0)
        all_ids.append(parent_id)
        url = "https://oapi.dingtalk.com/topapi/v2/department/listsub"
        resp = requests.post(
            url,
            params={"access_token": access_token},
            json={"dept_id": parent_id},
            timeout=10
        )
        data = resp.json()
        if data.get("errcode") == 0:
            for dept in data.get("result", []):
                queue.append(dept["dept_id"])

    return all_ids


def build_jobnumber_userid_map(access_token: str = None, force_refresh: bool = False) -> dict:
    """
    构建"工号 → UserID"映射字典，并缓存到本地文件。
    缓存有效期 12 小时，force_refresh=True 可强制刷新。
    同时尝试两种 API：通讯录列表 + HRM 花名册（互为补充）。
    """
    if not force_refresh and os.path.exists(USERID_MAP_CACHE_FILE):
        try:
            with open(USERID_MAP_CACHE_FILE, "r", encoding="utf-8") as f:
                cache = json.load(f)
            if time.time() < cache.get("expires_at", 0):
                return cache["map"]
        except Exception:
            pass

    if access_token is None:
        access_token = get_access_token()

    job_map = {}

    # ── 方法1：遍历通讯录部门，读取每位员工的 job_number ──────────────────
    dept_ids = _get_all_dept_ids(access_token)
    print(f"[DingTalk] 共找到 {len(dept_ids)} 个部门，开始遍历用户...")

    for dept_id in dept_ids:
        cursor = 0
        while True:
            url = "https://oapi.dingtalk.com/topapi/v2/user/list"
            resp = requests.post(
                url,
                params={"access_token": access_token},
                json={"dept_id": dept_id, "cursor": cursor, "size": 100,
                      "order_field": "custom", "contain_access_limit": False},
                timeout=15
            )
            data = resp.json()
            if data.get("errcode") != 0:
                print(f"[DingTalk] 部门 {dept_id} 用户列表失败: {data.get('errmsg')}")
                break

            result = data.get("result", {})
            for user in result.get("list", []):
                job_number = str(user.get("job_number", "")).strip()
                if job_number:
                    job_map[job_number] = user["userid"]

            if not result.get("has_more", False):
                break
            cursor = result.get("next_cursor", cursor + 100)

    print(f"[DingTalk] 通讯录方法：共找到 {len(job_map)} 条工号记录")

    # ── 方法2：HRM 花名册（补充通讯录可能遗漏的记录） ──────────────────────
    try:
        offset, size = 0, 50
        while True:
            url = "https://oapi.dingtalk.com/topapi/smartwork/hrm/employee/queryonjob"
            resp = requests.post(
                url,
                params={"access_token": access_token},
                json={"status_list": "2,3,5,-1", "offset": offset, "size": size},
                timeout=15
            )
            data = resp.json()
            if data.get("errcode") != 0:
                print(f"[DingTalk] HRM 接口失败: {data.get('errmsg')}")
                break

            result = data.get("result", {})
            userid_list = result.get("data_list", [])
            if not userid_list:
                break

            # 批量查用户详情（含工号）
            detail_url = "https://oapi.dingtalk.com/topapi/smartwork/hrm/employee/v2/list"
            detail_resp = requests.post(
                detail_url,
                params={"access_token": access_token},
                json={"userid_list": userid_list, "field_filter_list": ["sys_field"]},
                timeout=15
            )
            detail_data = detail_resp.json()
            if detail_data.get("errcode") == 0:
                for emp in detail_data.get("result", {}).get("records", []):
                    uid = emp.get("userid", "")
                    for field in emp.get("sys_fields", []):
                        if field.get("field_code") == "job_number":
                            vals = field.get("field_value_list", [])
                            if vals:
                                jn = str(vals[0]).strip()
                                if jn and uid:
                                    job_map[jn] = uid

            if not result.get("has_more", False):
                break
            offset += size
    except Exception as e:
        print(f"[DingTalk] HRM 方法异常（不影响主流程）: {e}")

    print(f"[DingTalk] 合并后共 {len(job_map)} 条工号记录")

    with open(USERID_MAP_CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump({"map": job_map, "expires_at": time.time() + USERID_MAP_CACHE_TTL}, f, ensure_ascii=False)

    return job_map


def get_userid_by_jobnumber(job_number: str, job_map: dict = None):
    """
    通过工号获取钉钉 UserID。
    job_map 可传入已缓存的映射，避免重复请求。
    """
    if job_map is None:
        job_map = build_jobnumber_userid_map()
    return job_map.get(str(job_number).strip())


# ─── 发送工作通知 ─────────────────────────────────────────────────────────────

def send_work_notification(userid_list: list, title: str, msg_text: str, access_token: str = None) -> dict:
    """
    发送钉钉工作通知（Markdown 格式）给指定员工列表。

    参数:
        userid_list: 收件人 UserID 列表
        title:       消息标题（在通知栏显示）
        msg_text:    消息正文（支持 Markdown）
        access_token: 可选，不传则自动获取

    返回:
        接口响应 dict，errcode=0 表示成功
    """
    if access_token is None:
        access_token = get_access_token()

    if not userid_list:
        return {"errcode": -1, "errmsg": "userid_list 为空，未发送任何消息"}

    # 钉钉单次最多发送 100 人，超过则分批
    results = []
    batch_size = 100
    for i in range(0, len(userid_list), batch_size):
        batch = userid_list[i: i + batch_size]
        url = "https://oapi.dingtalk.com/topapi/message/corpconversation/asyncsend_v2"
        payload = {
            "agent_id": DINGTALK_AGENT_ID,
            "userid_list": ",".join(batch),
            "msg": {
                "msgtype": "markdown",
                "markdown": {
                    "title": title,
                    "text": msg_text
                }
            }
        }
        resp = requests.post(url, params={"access_token": access_token}, json=payload, timeout=15)
        results.append(resp.json())

    # 只要有一个批次失败就返回失败信息
    for r in results:
        if r.get("errcode") != 0:
            return r
    return results[-1] if results else {"errcode": -1, "errmsg": "无发送结果"}


def check_send_progress(task_id: int, access_token: str = None) -> dict:
    """
    查询工作通知的实际送达进度。
    返回 dict 包含 progress（进度百分比）和 invalid_user_id_list（送达失败的用户）。
    """
    if access_token is None:
        access_token = get_access_token()
    url = "https://oapi.dingtalk.com/topapi/message/corpconversation/getsendprogress"
    resp = requests.post(
        url,
        params={"access_token": access_token},
        json={"agent_id": DINGTALK_AGENT_ID, "task_id": task_id},
        timeout=10
    )
    return resp.json()


def get_send_result(task_id: int, access_token: str = None) -> dict:
    """
    查询工作通知每个接收人的实际读取状态（已读/未读/失败）。
    """
    if access_token is None:
        access_token = get_access_token()
    url = "https://oapi.dingtalk.com/topapi/message/corpconversation/getsendresult"
    resp = requests.post(
        url,
        params={"access_token": access_token},
        json={"agent_id": DINGTALK_AGENT_ID, "task_id": task_id},
        timeout=10
    )
    return resp.json()
