import streamlit as st
import sqlite3
import re
import pickle
from datetime import datetime
import os

# --- 路径（绝对路径，确保两个应用读写同一个数据库）---
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_FILE = os.path.join(BASE_DIR, 'probation_data.db')
EXCEL_CACHE_FILE = os.path.join(BASE_DIR, 'last_uploaded_excel.pkl')

def load_roster():
    """加载 HRBP 上传的花名册缓存，返回 DataFrame 或 None"""
    if os.path.exists(EXCEL_CACHE_FILE):
        try:
            with open(EXCEL_CACHE_FILE, 'rb') as f:
                cache = pickle.load(f)
            return cache.get('df')
        except Exception:
            return None
    return None

def init_db():
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS form_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            emp_id TEXT NOT NULL UNIQUE,
            emp_name TEXT NOT NULL,
            collaborators TEXT NOT NULL,
            submit_time DATETIME NOT NULL,
            is_reminded INTEGER DEFAULT 0,
            reminded_by TEXT DEFAULT NULL,
            remind_time DATETIME DEFAULT NULL
        )
    ''')
    conn.commit()
    conn.close()

init_db()

# --- 页面基本配置 ---
st.set_page_config(page_title="转正协作方填写", layout="centered")

# --- 模拟员工登录（侧边栏）---
st.sidebar.title("🔧 模拟员工登录")
st.sidebar.info("在正式环境中，员工点击钉钉链接后会自动识别身份。这里手动输入来模拟。")

raw_emp_id = st.sidebar.text_input("⚠️ 工号（必填，例如: 001607）:", value="", placeholder="请输入工号")
raw_emp_name = st.sidebar.text_input("⚠️ 姓名（必填）:", value="", placeholder="请输入真实姓名")

# 标准化：去除首尾空格
emp_id = raw_emp_id.strip()
emp_name = raw_emp_name.strip()

# 必填校验
if not emp_id or not emp_name:
    missing = []
    if not emp_id:
        missing.append("**工号**")
    if not emp_name:
        missing.append("**姓名**")
    st.warning(f"👈 请先在左侧侧边栏填写 {' 和 '.join(missing)}，再继续操作。")
    st.stop()

# 工号格式校验：6位数字（如 001607）或 SX+4位数字（如 SX0027）
def is_valid_emp_id(eid):
    return bool(re.fullmatch(r'\d{6}', eid) or re.fullmatch(r'SX\d{4}', eid, re.IGNORECASE))

if not is_valid_emp_id(emp_id):
    st.error("❌ 工号格式不正确！\n\n请输入 **6位数字**（如 `001607`）或实习生工号 **SX+4位数字**（如 `SX0027`）。")
    st.stop()

# 花名册交叉比对（有缓存才校验，无缓存跳过）
roster_df = load_roster()
if roster_df is not None and '工号' in roster_df.columns and '姓名' in roster_df.columns:
    roster_df['_工号_key'] = roster_df['工号'].astype(str).str.strip()
    matched_rows = roster_df[roster_df['_工号_key'] == emp_id]
    if matched_rows.empty:
        st.error(f"❌ 未在本次名单中找到工号 **{emp_id}**，请核实工号是否填写正确，或联系 HRBP 确认您是否在本批次名单内。")
        st.stop()
    else:
        roster_name = str(matched_rows.iloc[0]['姓名']).strip()
        if roster_name != emp_name:
            st.error(f"❌ 工号 **{emp_id}** 对应姓名与您填写的 **{emp_name}** 不符，请核实工号或姓名后重新填写。")
            st.stop()

# --- 主页面内容 ---
st.title("📝 试用期转正答辩 - 协作方名单收集")
st.markdown(f"**你好，{emp_name}！** 恭喜你进入转正环节。")
st.markdown("请在下方填写需要参与你转正答辩的协作方名单（**最少 2 人，最多 5 人**）。")
st.info("💡 提示：如果提交后需要修改，可以再次打开此链接重新提交，系统会自动覆盖之前的记录。")

st.markdown("---")

# --- 动态表单逻辑 ---
if 'collab_count' not in st.session_state:
    st.session_state.collab_count = 4

def add_collab():
    if st.session_state.collab_count < 5:
        st.session_state.collab_count += 1

def remove_collab():
    if st.session_state.collab_count > 2:
        st.session_state.collab_count -= 1

with st.form("collab_form"):
    collaborators = []
    for i in range(st.session_state.collab_count):
        if i == 0:
            label = "你的直属上级："
        elif i == 1:
            label = "你的导师："
        else:
            label = f"你的协作方{i-1}："
        name = st.text_input(label, key=f"collab_{i}")
        collaborators.append(name)

    st.markdown("<br>", unsafe_allow_html=True)
    submitted = st.form_submit_button("✅ 确认提交", type="primary", use_container_width=True)

col1, col2, col3 = st.columns([1, 1, 2])
with col1:
    st.button("➕ 增加一人", on_click=add_collab, disabled=(st.session_state.collab_count >= 5))
with col2:
    st.button("➖ 减少一人", on_click=remove_collab, disabled=(st.session_state.collab_count <= 2))

# --- 处理提交逻辑 ---
if submitted:
    valid_collabs = [n.strip() for n in collaborators if n.strip()]

    if len(valid_collabs) < 2:
        st.error("❌ 提交失败：请至少填写【直属上级】和【一位协作方/导师】的姓名！（最少2人）")
    else:
        collabs_str = ", ".join(valid_collabs)
        now_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        try:
            conn = sqlite3.connect(DB_FILE)
            c = conn.cursor()
            c.execute('''
                INSERT INTO form_records (emp_id, emp_name, collaborators, submit_time)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(emp_id) DO UPDATE SET
                    emp_name=excluded.emp_name,
                    collaborators=excluded.collaborators,
                    submit_time=excluded.submit_time
            ''', (emp_id, emp_name, collabs_str, now_time))
            conn.commit()
            conn.close()
            st.success(f"🎉 提交成功！已记录您的协作方名单：{collabs_str}")
            st.balloons()
        except Exception as e:
            st.error(f"❌ 数据库保存失败：{e}")
