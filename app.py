import streamlit as st
from streamlit_autorefresh import st_autorefresh
import pandas as pd
from datetime import datetime
import sqlite3
import os
import pickle
import json
import re
from dingtalk import get_access_token, build_jobnumber_userid_map, get_userid_by_jobnumber, send_work_notification, check_send_progress

def make_links_clickable(text: str) -> str:
    """将文本中的裸 URL 转成 Markdown 可点击链接，已是 [title](url) 格式的不重复处理"""
    return re.sub(r'(?<!\()(?<!\])(https?://[^\s\)\]]+)', r'[\1](\1)', text)

# --- 路径（用绝对路径，避免工作目录不同导致找不到文件）---
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_FILE = os.path.join(BASE_DIR, 'probation_data.db')
EXCEL_CACHE_FILE = os.path.join(BASE_DIR, 'last_uploaded_excel.pkl')
TEMPLATES_FILE = os.path.join(BASE_DIR, 'hrbp_templates.json')

# ── 默认文案 ───────────────────────────────────────────────────────────────────
DEFAULT_TEMPLATE_A = "Hi **{姓名}**，您的试用期将于 **{到期日}** 结束。\n\n请点击以下链接提交您的转正答辩协作方名单：\nhttp://\n\n如有疑问请联系HRBP。"
DEFAULT_TEMPLATE_B = "**{姓名}** 你好呀，恭喜你进入转正环节，请参考以下说明完成转正流程～\n\n**step 1: 提交转正材料。**\n请在 10 天内提供你的转正答辩材料并将链接开放给你的导师、组长，同时将链接提交至【试用期转正答辩通知】中。\n⚠️当前转正流程已简化，无需线下答辩，仅提交转正材料即可。\n\n**step 2: 发起转正申请。**\n钉钉工作台-智能人事中提交【试用期转正】\n\n⚠️转正申请中第8条，工作产出和结果写的太精简可能会被驳回哦～"
DEFAULT_REMIND_TEMPLATE = "Hi **{姓名}**，HR已收到你的转正答辩协作方名单。\n\n请尽快前往钉钉【工作台】-【智能人事】-【试用期转正】发起正式的转正申请流程。如有疑问请联系HRBP。"
DEFAULT_PATH_A_LEVELS = ["高级", "资深", "专家"]

def load_hrbp_templates(hrbp_name: str) -> dict:
    """读取指定 HRBP 的已保存文案模板"""
    if not hrbp_name or not os.path.exists(TEMPLATES_FILE):
        return {}
    try:
        with open(TEMPLATES_FILE, 'r', encoding='utf-8') as f:
            all_templates = json.load(f)
        return all_templates.get(hrbp_name, {})
    except Exception:
        return {}

def save_hrbp_templates(hrbp_name: str, templates: dict):
    """保存指定 HRBP 的文案模板"""
    if not hrbp_name:
        return
    all_templates = {}
    if os.path.exists(TEMPLATES_FILE):
        try:
            with open(TEMPLATES_FILE, 'r', encoding='utf-8') as f:
                all_templates = json.load(f)
        except Exception:
            pass
    all_templates[hrbp_name] = templates
    with open(TEMPLATES_FILE, 'w', encoding='utf-8') as f:
        json.dump(all_templates, f, ensure_ascii=False, indent=2)

def save_excel_cache(df, filename):
    """将上传的 DataFrame 和文件名保存到本地缓存文件"""
    cache = {
        'df': df,
        'filename': filename,
        'upload_time': datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    }
    with open(EXCEL_CACHE_FILE, 'wb') as f:
        pickle.dump(cache, f)

def load_excel_cache():
    """从本地缓存文件读取上次上传的 DataFrame"""
    if os.path.exists(EXCEL_CACHE_FILE):
        try:
            with open(EXCEL_CACHE_FILE, 'rb') as f:
                return pickle.load(f)
        except Exception:
            return None
    return None

def get_submitted_records():
    """从数据库获取所有已提交的名单记录"""
    if not os.path.exists(DB_FILE):
        return pd.DataFrame()
    try:
        conn = sqlite3.connect(DB_FILE)
        # 读取数据并按照提交时间倒序排列（最新的在最上面）
        df = pd.read_sql_query("SELECT emp_id as '工号', emp_name as '姓名', collaborators as '协作方名单', submit_time as '最新提交时间', is_reminded as '是否已催办', reminded_by as '催办人', remind_time as '催办时间' FROM form_records ORDER BY submit_time DESC", conn)
        conn.close()
        return df
    except Exception as e:
        # 如果报错，在页面上显示出来方便排查
        st.error(f"读取数据库失败: {e}")
        return pd.DataFrame()

def mark_as_reminded(emp_id, hrbp_name="当前HRBP"):
    """在数据库中标记该员工已被催办"""
    try:
        conn = sqlite3.connect(DB_FILE)
        c = conn.cursor()
        now_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        c.execute('''
            UPDATE form_records 
            SET is_reminded = 1, reminded_by = ?, remind_time = ?
            WHERE emp_id = ?
        ''', (hrbp_name, now_time, emp_id))
        conn.commit()
        conn.close()
    except Exception as e:
        st.error(f"标记催办状态失败: {e}")

# 设置页面基本信息
st.set_page_config(page_title="转正自动化工具", layout="wide")

# 每15秒自动刷新一次，让提交状态实时同步（不影响正常操作）
st_autorefresh(interval=15000, limit=None, key="auto_refresh")

# --- 全局自定义 CSS 样式 ---
st.markdown("""
<style>
/* 优化所有普通按钮的外观 */
div.stButton > button:first-child {
    border-radius: 8px;
    font-weight: 500;
    transition: all 0.2s ease;
    white-space: nowrap; /* 强制按钮文字不换行 */
    overflow: hidden;
    text-overflow: ellipsis;
    box-shadow: 0 2px 4px rgba(0,0,0,0.05);
}
/* 鼠标悬浮时的动效 */
div.stButton > button:first-child:hover {
    transform: translateY(-1px);
    box-shadow: 0 4px 8px rgba(0,0,0,0.1);
}

/* 专门针对右侧刷新按钮的样式调整，使其更像一个小图标按钮 */
.refresh-btn-container {
    display: flex;
    justify-content: flex-end;
    align-items: center;
    height: 100%;
}
</style>
""", unsafe_allow_html=True)

# --- 侧边栏：HRBP 身份 ---
st.sidebar.markdown("### 👤 当前操作人")
hrbp_name = st.sidebar.text_input(
    "请输入您的姓名",
    value=st.session_state.get("hrbp_name", ""),
    placeholder="例如：张三",
    help="输入姓名后，系统将自动记住您的文案模板设置。"
)
if hrbp_name != st.session_state.get("hrbp_name", ""):
    st.session_state["hrbp_name"] = hrbp_name
    # 切换身份时清空已加载的模板缓存，触发重新加载
    for k in ["tpl_a", "tpl_b", "tpl_remind", "tpl_levels"]:
        st.session_state.pop(k, None)

# 加载该 HRBP 的保存模板（仅在首次或切换身份时读取一次）
if hrbp_name and "tpl_a" not in st.session_state:
    saved = load_hrbp_templates(hrbp_name)
    st.session_state["tpl_a"] = saved.get("template_a", DEFAULT_TEMPLATE_A)
    st.session_state["tpl_b"] = saved.get("template_b", DEFAULT_TEMPLATE_B)
    st.session_state["tpl_remind"] = saved.get("template_remind", DEFAULT_REMIND_TEMPLATE)
    st.session_state["tpl_levels"] = saved.get("path_a_levels", DEFAULT_PATH_A_LEVELS)

st.sidebar.markdown("---")

# --- 侧边栏导航 ---
st.sidebar.markdown("""
<div style="text-align: center; padding-bottom: 20px;">
    <h2 style="color: #2C3E50; margin-bottom: 5px;">📑 快速导航</h2>
    <p style="color: #7F8C8D; font-size: 13px; margin-top: 0;">点击下方卡片快速跳转</p>
</div>

<style>
.nav-card {
    display: block;
    padding: 12px 15px;
    margin-bottom: 12px;
    background-color: white;
    border-radius: 8px;
    border: 1px solid #E0E6ED;
    text-decoration: none !important;
    color: #34495E !important;
    font-weight: 500;
    font-size: 14px;
    transition: all 0.2s ease;
    box-shadow: 0 1px 3px rgba(0,0,0,0.02);
    border-left: 4px solid transparent;
}
.nav-card:hover {
    transform: translateY(-2px);
    box-shadow: 0 4px 6px rgba(0,0,0,0.05);
    background-color: #F8F9FA;
}
.nav-card-1 { border-left-color: #34495E; }
.nav-card-2 { border-left-color: #F39C12; }
.nav-card-3 { border-left-color: #8E44AD; }
.nav-card-4 { border-left-color: #1ABC9C; }

.nav-icon {
    margin-right: 8px;
    font-size: 16px;
}
</style>

<a href="#step1" class="nav-card nav-card-1">
    <span class="nav-icon">📁</span> 第一步：读取与展示数据
</a>
<a href="#step2" class="nav-card nav-card-2">
    <span class="nav-icon">⏰</span> 第二步：自动筛选快到期
</a>
<a href="#step3" class="nav-card nav-card-3">
    <span class="nav-icon">⚙️</span> 第三步：配置规则与发送
</a>
<a href="#step4" class="nav-card nav-card-4">
    <span class="nav-icon">📊</span> 第四步：员工状态与催办
</a>
""", unsafe_allow_html=True)

st.sidebar.markdown("<br>", unsafe_allow_html=True)
st.sidebar.info("💡 提示：如果页面内容太长，您随时可以通过这里的导航栏快速定位。")

st.sidebar.markdown("---")
st.sidebar.markdown("### 🔧 钉钉诊断工具")
if st.sidebar.button("🔍 诊断钉钉连接", use_container_width=True):
    with st.sidebar:
        with st.spinner("诊断中..."):
            diag_lines = []
            try:
                from dingtalk import get_access_token, build_jobnumber_userid_map
                token = get_access_token()
                diag_lines.append("✅ AccessToken 获取成功")

                job_map = build_jobnumber_userid_map(token, force_refresh=True)
                diag_lines.append(f"✅ 通讯录共找到 **{len(job_map)}** 条工号记录")

                if job_map:
                    sample = list(job_map.items())[:8]
                    sample_str = "\n".join([f"- 工号 `{k}` → `{v}`" for k, v in sample])
                    diag_lines.append(f"📋 工号样本（前8条）：\n{sample_str}")
                else:
                    diag_lines.append("⚠️ 未读取到任何工号，可能是权限不足或通讯录工号字段为空")

                for line in diag_lines:
                    st.markdown(line)
            except Exception as e:
                st.error(f"❌ 诊断失败：{e}")

st.markdown("""
<div style="text-align: center; margin-bottom: 30px; padding-top: 20px;">
    <h1 style="color: #1E1E1E; margin-bottom: 10px;">🎯 试用期转正自动化工具 <span style="color: #007FFF; font-size: 0.5em; vertical-align: middle; background: #E6F0FF; padding: 5px 12px; border-radius: 20px; border: 1px solid #B3D4FF;">HRBP 操作台 V1.2</span></h1>
</div>
""", unsafe_allow_html=True)

st.markdown("<div id='step1'></div>", unsafe_allow_html=True)
st.markdown("""
<div style="background-color: #F8F9FA; padding: 15px 20px; border-radius: 10px; border-left: 6px solid #34495E; margin-bottom: 20px; box-shadow: 0 2px 4px rgba(0,0,0,0.05);">
    <h3 style="margin: 0; color: #2C3E50; font-size: 20px;">📁 第一步：读取与展示数据</h3>
    <p style="margin: 5px 0 0 0; color: #7F8C8D; font-size: 14px;">请在下方上传您的员工名单 Excel 表格，系统将自动进行解析。</p>
</div>
""", unsafe_allow_html=True)

# 文件上传组件
uploaded_file = st.file_uploader("重新上传员工名单 (支持 .xlsx 或 .xls 格式)", type=["xlsx", "xls"])

# --- 数据加载逻辑：优先使用新上传的，否则读取缓存 ---
df = None
data_source_info = ""

if uploaded_file is not None:
    try:
        df = pd.read_excel(uploaded_file, dtype={'工号': str})
        save_excel_cache(df, uploaded_file.name)
        data_source_info = f"✅ 已加载新上传的文件：**{uploaded_file.name}**"
    except Exception as e:
        st.error(f"❌ 读取上传文件时出错：{e}")
else:
    cache = load_excel_cache()
    if cache is not None:
        df = cache['df']
        data_source_info = f"📂 使用上次上传的记录：**{cache['filename']}**（上传时间：{cache['upload_time']}）"

if df is not None:
    try:
        st.info(data_source_info)
        
        with st.expander("👀 点击查看全部数据预览 (已折叠)"):
            st.dataframe(df)
            st.info(f"📊 统计信息：共读取到 {len(df)} 名员工数据。")
        
        # 检查关键列是否存在
        required_columns = ["姓名", "工号", "试用期预计到期日期", "面试定级"]
        missing_columns = [col for col in required_columns if col not in df.columns]
        
        if missing_columns:
            st.error(f"❌ 表格中缺少关键列：{', '.join(missing_columns)}，请检查您的 Excel 表头。")
        else:
            st.markdown("<div id='step2'></div>", unsafe_allow_html=True)
            st.markdown("""
            <div style="background-color: #FFF9E6; padding: 15px 20px; border-radius: 10px; border-left: 6px solid #F39C12; margin-top: 40px; margin-bottom: 20px; box-shadow: 0 2px 4px rgba(0,0,0,0.05);">
                <h3 style="margin: 0; color: #D68910; font-size: 20px;">⏰ 第二步：自动筛选快到期员工</h3>
                <p style="margin: 5px 0 0 0; color: #9C640C; font-size: 14px;">设置预警天数，系统将自动揪出即将到期的员工名单，并支持自定义展示列。</p>
            </div>
            """, unsafe_allow_html=True)
            
            # 让 HRBP 选择预警天数区间
            col1, col2, col3 = st.columns([1, 1, 2])
            with col1:
                warning_days_min = st.number_input(
                    "距离到期最少天数",
                    min_value=0, max_value=365, value=0, step=1,
                    help="筛选「距离到期天数 ≥ 此值」的员工，填 0 表示包含今天到期的员工。"
                )
            with col2:
                warning_days_max = st.number_input(
                    "距离到期最多天数",
                    min_value=0, max_value=365, value=30, step=1,
                    help="筛选「距离到期天数 ≤ 此值」的员工，例如填 30 表示最多还有 30 天到期。"
                )

            if warning_days_min > warning_days_max:
                st.warning("⚠️ 最少天数不能大于最多天数，请重新输入。")
                warning_days_min, warning_days_max = 0, 30

            # 核心计算逻辑
            df['试用期预计到期日期'] = pd.to_datetime(df['试用期预计到期日期'], errors='coerce')
            today = pd.Timestamp(datetime.today().date())
            df['距离到期天数'] = (df['试用期预计到期日期'] - today).dt.days

            target_df = df[
                (df['距离到期天数'] >= warning_days_min) &
                (df['距离到期天数'] <= warning_days_max)
            ].copy()
            target_df = target_df.sort_values(by='距离到期天数')

            # --- 细节优化：格式化日期，只保留年月日 ---
            target_df['试用期预计到期日期'] = target_df['试用期预计到期日期'].dt.strftime('%Y-%m-%d')

            if warning_days_min == 0:
                range_desc = f"{warning_days_max} 天内"
            else:
                range_desc = f"{warning_days_min} ~ {warning_days_max} 天"

            if len(target_df) > 0:
                st.success(f"🎉 计算完成！共有 **{len(target_df)}** 名员工的试用期将在 **{range_desc}** 到期。")
                
                # --- 新增：读取数据库，看看预警名单里谁已经交了名单 ---
                submitted_df = get_submitted_records()
                
                # 给 target_df 增加一列“提交状态”
                if not submitted_df.empty:
                    # 工号标准化后再合并，避免"001607"vs"1607"导致匹配失败
                    target_df['_工号_key'] = target_df['工号'].astype(str).str.strip()
                    submitted_df['_工号_key'] = submitted_df['工号'].astype(str).str.strip()
                    sub_cols = submitted_df[['_工号_key', '协作方名单', '最新提交时间', '是否已催办', '催办人', '催办时间']]
                    target_df = target_df.merge(sub_cols, on='_工号_key', how='left')
                    target_df.drop(columns=['_工号_key'], inplace=True)
                    submitted_df.drop(columns=['_工号_key'], inplace=True, errors='ignore')
                    target_df['转正状态'] = target_df.apply(
                        lambda row: '✅ 已交名单' if pd.notnull(row['协作方名单']) else '⏳ 待处理',
                        axis=1
                    )
                else:
                    target_df['转正状态'] = '⏳ 待处理'
                    target_df['协作方名单'] = None
                    target_df['最新提交时间'] = None
                    target_df['是否已催办'] = 0
                    target_df['催办人'] = None
                    target_df['催办时间'] = None
                
                # --- 细节优化：允许 HRBP 自定义展示列 ---
                col_title2, col_btn2 = st.columns([8, 2])
                with col_title2:
                    st.markdown("<div style='display:flex; align-items:center; height:38px;'><h4 style='margin:0;'>📋 预警名单预览</h4></div>", unsafe_allow_html=True)
                with col_btn2:
                    if st.button("🔄 刷新数据", key="refresh_step2", type="secondary", use_container_width=True):
                        st.rerun()
                        
                all_cols = target_df.columns.tolist()
                default_display_cols = ["姓名", "工号", "一级部门", "面试定级", "转正状态", "协作方名单", "最新提交时间", "试用期预计到期日期", "距离到期天数"]
                actual_default_cols = [col for col in default_display_cols if col in all_cols]
                
                selected_cols = st.multiselect(
                    "⚙️ 增删展示列：",
                    options=all_cols,
                    default=actual_default_cols
                )
                
                # Streamlit 原生的 dataframe/data_editor 暂时不支持直接拖拽表头来持久化改变列顺序。
                # 业界标准的做法是：提供一个更高级的表格组件 st_aggrid，或者使用更直观的列排序组件。
                # 为了保持轻量化，我们使用 st.dataframe，并告知用户通过下拉框的先后顺序来决定表格列的顺序。
                st.info("💡 提示：表格的列顺序由上方输入框中标签的先后顺序决定。您可以先删除某个标签，再重新添加它，它就会排到最后面。")
                
                st.dataframe(
                    target_df[selected_cols],
                    use_container_width=True,
                    hide_index=True
                )
                
                st.markdown("<div id='step3'></div>", unsafe_allow_html=True)
                st.markdown("""
                <div style="background-color: #F4ECF7; padding: 15px 20px; border-radius: 10px; border-left: 6px solid #8E44AD; margin-top: 40px; margin-bottom: 20px; box-shadow: 0 2px 4px rgba(0,0,0,0.05);">
                    <h3 style="margin: 0; color: #76448A; font-size: 20px;">⚙️ 第三步：配置转正规则与模拟发送</h3>
                    <p style="margin: 5px 0 0 0; color: #512E5F; font-size: 14px;">为不同职级的员工分配不同的转正路径，并自定义钉钉推送文案。</p>
                </div>
                """, unsafe_allow_html=True)
                
                # 规则配置区域
                st.markdown("请定义哪些级别需要**全流程答辩**（路径A），其余级别将默认走**仅交材料**（路径B）。")
                
                # 预设级别 + 表格中可能存在的其他级别
                predefined_levels = ["初级", "中级", "高级", "资深", "专家"]
                excel_levels = target_df['面试定级'].dropna().unique().tolist()
                
                # 合并去重，保持预设顺序在前
                all_levels = predefined_levels.copy()
                for lvl in excel_levels:
                    if lvl not in all_levels:
                        all_levels.append(lvl)
                
                # 默认选中级别：优先用已保存的，其次用系统默认
                saved_levels = st.session_state.get("tpl_levels", DEFAULT_PATH_A_LEVELS)
                valid_saved_levels = [l for l in saved_levels if l in all_levels]

                # 让 HRBP 选择哪些级别需要答辩
                path_a_levels = st.multiselect(
                    "📌 请选择需要【全流程答辩（路径A）】的面试定级：",
                    options=all_levels,
                    default=valid_saved_levels if valid_saved_levels else DEFAULT_PATH_A_LEVELS,
                    help="选中的级别将收到收集名单的链接，未选中的将只收到提交材料的提醒。"
                )
                
                # 文案配置
                st.markdown("📝 **自定义提醒文案** (支持变量：`{姓名}`, `{到期日}`)")
                st.info("💡 **关于钉钉消息格式的说明：**\n钉钉的自动推送消息（工作通知/机器人）**不支持**像 Word 那样复杂的颜色和内联图片。它最支持的是 **Markdown 格式**（支持加粗、换行、链接）。\n因此，我为您配置了支持 Markdown 的输入框，您可以直接在这里使用 Markdown 语法，或者在下方单独上传图片。")
                
                col_a, col_b = st.columns(2)
                with col_a:
                    msg_template_a = st.text_area(
                        "路径A (全流程答辩) 提醒文案 (支持 Markdown)：",
                        value=st.session_state.get("tpl_a", DEFAULT_TEMPLATE_A),
                        height=350,
                        key="input_tpl_a"
                    )
                    
                with col_b:
                    msg_template_b = st.text_area(
                        "路径B (仅交材料) 提醒文案 (支持 Markdown)：",
                        value=st.session_state.get("tpl_b", DEFAULT_TEMPLATE_B),
                        height=350,
                        key="input_tpl_b"
                    )
                    
                st.markdown("📎 **附加图片（选填）**：上传本地截图，将在预览中显示。部署至云服务器后可同步发送至钉钉。")
                col_img_a, col_img_b = st.columns(2)
                with col_img_a:
                    img_file_a = st.file_uploader("路径A 附加图片", type=["png", "jpg", "jpeg", "gif"], key="img_file_a")
                with col_img_b:
                    img_file_b = st.file_uploader("路径B 附加图片", type=["png", "jpg", "jpeg", "gif"], key="img_file_b")

                # --- 新增：预览功能与一键收起 ---
                st.markdown("---")
                col_preview, col_send = st.columns([1, 1])
                
                with col_preview:
                    if st.button("👀 预览所有人的发送内容", type="secondary", use_container_width=True):
                        st.session_state.show_preview = True
                with col_send:
                    if st.button("🚀 正式发送钉钉提醒", type="primary", use_container_width=True):
                        with st.spinner("正在发送，请稍候..."):
                            try:
                                token = get_access_token()
                                job_map = build_jobnumber_userid_map(token)
                                success_list, fail_list = [], []

                                for _, row in target_df.iterrows():
                                    name = str(row['姓名'])
                                    job_no = str(row['工号']).strip()
                                    level = row['面试定级']
                                    expire_date = str(row['试用期预计到期日期']) if pd.notnull(row['试用期预计到期日期']) else '未知'

                                    template = msg_template_a if level in path_a_levels else msg_template_b
                                    final_msg = template.replace("{姓名}", name).replace("{到期日}", expire_date)
                                    # 裸URL自动转成可点击链接
                                    final_msg = make_links_clickable(final_msg)
                                    # 本地测试阶段不附加图片（云部署后可加）

                                    userid = get_userid_by_jobnumber(job_no, job_map)
                                    if userid is None:
                                        fail_list.append(f"{name}（工号 {job_no}，钉钉未找到）")
                                        continue

                                    result = send_work_notification([userid], "转正提醒", final_msg, token)
                                    if result.get("errcode") == 0:
                                        task_id = result.get("task_id")
                                        success_list.append((name, task_id))
                                    else:
                                        fail_list.append(f"{name}（接口错误：{result.get('errmsg')}）")

                                if success_list:
                                    if st.session_state.get("hrbp_name"):
                                        save_hrbp_templates(st.session_state["hrbp_name"], {
                                            "template_a": msg_template_a,
                                            "template_b": msg_template_b,
                                            "template_remind": st.session_state.get("tpl_remind", DEFAULT_REMIND_TEMPLATE),
                                            "path_a_levels": path_a_levels,
                                        })
                                    names_only = [n for n, _ in success_list]
                                    st.success(f"✅ 消息已提交发送，共 {len(success_list)} 人：{', '.join(names_only)}")
                                    st.balloons()



                                if fail_list:
                                    st.warning(f"⚠️ 以下 {len(fail_list)} 人发送失败：\n" + "\n".join(f"- {x}" for x in fail_list))
                            except Exception as e:
                                st.error(f"❌ 发送失败，请检查网络或应用权限：{e}")
                        
                # 如果点击了预览按钮，则展示预览区域
                if st.session_state.get('show_preview', False):
                    st.markdown("### 📱 钉钉消息发送预览")
                    
                    if st.button("⬆️ 一键收起预览", key="close_preview_top"):
                        st.session_state.show_preview = False
                        st.rerun()
                    st.markdown("### 📱 钉钉消息发送模拟记录")
                    
                    # 模拟发送过程
                    for index, row in target_df.iterrows():
                        name = row['姓名']
                        level = row['面试定级']
                        
                        # 格式化日期：因为前面我们已经把这列变成了字符串 (YYYY-MM-DD)，所以这里不需要再调用 strftime 了
                        # 直接读取字符串即可，如果为空则显示'未知'
                        expire_date = str(row['试用期预计到期日期']) if pd.notnull(row['试用期预计到期日期']) else '未知'
                        
                        # 替换文案里的变量 (此时 msg_template 是 HTML 格式)
                        if level in path_a_levels:
                            path_type = "路径A (全流程答辩)"
                            final_msg = msg_template_a.replace("{姓名}", str(name)).replace("{到期日}", expire_date)
                            icon = "🔴"
                        else:
                            path_type = "路径B (仅交材料)"
                            final_msg = msg_template_b.replace("{姓名}", str(name)).replace("{到期日}", expire_date)
                            icon = "🟢"
                        
                        # 放弃 streamlit_quill 复杂的 HTML 渲染，改回最稳定、最符合钉钉真实发送场景的方案：
                        # 文本框 + 独立图片上传。因为钉钉的机器人消息/工作通知本来就不支持复杂的富文本（不支持内联颜色、复杂排版）。
                        # 钉钉通常发送的是 Markdown 格式或 "文字+图片" 格式。
                        
                        with st.container():
                            st.markdown(f"""
                            <div style="border: 1px solid #e0e0e0; border-radius: 8px; padding: 15px; margin-bottom: 20px; background-color: #f9f9f9;">
                                <div style="font-size: 14px; color: #666; margin-bottom: 10px; border-bottom: 1px solid #eee; padding-bottom: 10px;">
                                    {icon} <b>发送给：</b> {name} (工号: {row['工号']} | 级别: {level}) <br>
                                    <b>匹配规则：</b> {path_type}
                                </div>
                                <div style="background-color: white; padding: 15px; border-radius: 5px; border-left: 4px solid #007FFF; font-family: sans-serif;">
                                    {final_msg}
                                </div>
                            </div>
                            """, unsafe_allow_html=True)
                            
                            # 如果有上传图片，展示预览
                            attached_file = img_file_a if path_type == "路径A (全流程答辩)" else img_file_b
                            if attached_file is not None:
                                st.image(attached_file, caption="附带的操作截图（预览）", width=300)
                    
                    if st.button("⬆️ 一键收起预览", key="close_preview_bottom"):
                        st.session_state.show_preview = False
                        st.rerun()
                    
                    st.info("💡 提示：在正式上线时，点击上方的【正式发送】按钮将真实调用钉钉接口。")

                # --- 新增：第四步 催办与正式发起 ---
                st.markdown("<div id='step4'></div>", unsafe_allow_html=True)
                st.markdown("""
                <div style="background-color: #E8F8F5; padding: 15px 20px; border-radius: 10px; border-left: 6px solid #1ABC9C; margin-top: 40px; margin-bottom: 20px; box-shadow: 0 2px 4px rgba(0,0,0,0.05);">
                    <h3 style="margin: 0; color: #117A65; font-size: 20px;">📊 第四步：员工提交状态看板与后续操作</h3>
                    <p style="margin: 5px 0 0 0; color: #0E6251; font-size: 14px;">实时查看员工名单提交进度，并一键发送正式的转正申请提醒。</p>
                </div>
                """, unsafe_allow_html=True)

                # 每次渲染第四步时重新读取数据库全量记录，不依赖工号匹配
                submitted_df = get_submitted_records()
                last_refresh = datetime.now().strftime('%H:%M:%S')

                col_s4_text, col_s4_btn = st.columns([8, 2])
                with col_s4_text:
                    if submitted_df.empty:
                        st.markdown(f"<div style='display:flex; align-items:center; height:38px; font-size:15px;'>目前还没有员工提交协作方名单。（截至 {last_refresh}）</div>", unsafe_allow_html=True)
                    else:
                        st.markdown(f"<div style='display:flex; align-items:center; height:38px; font-size:15px;'>👇 <b>共 {len(submitted_df)} 名员工已提交名单，可一键发送转正申请提醒：</b>（截至 {last_refresh}）</div>", unsafe_allow_html=True)
                with col_s4_btn:
                    if st.button("🔄 刷新进度", key="refresh_step4", type="secondary", use_container_width=True):
                        st.rerun()

                # 同步更新 target_df 提交状态（用于第二步表格显示）
                if not submitted_df.empty:
                    target_df = target_df.drop(columns=['协作方名单', '最新提交时间', '是否已催办', '催办人', '催办时间', '转正状态'], errors='ignore')
                    target_df = target_df.merge(submitted_df[['工号', '协作方名单', '最新提交时间', '是否已催办', '催办人', '催办时间']], on='工号', how='left')
                    target_df['转正状态'] = target_df.apply(
                        lambda row: '✅ 已交名单' if pd.notnull(row.get('协作方名单')) else '⏳ 待处理', axis=1
                    )
                else:
                    target_df['转正状态'] = '⏳ 待处理'

                if not submitted_df.empty:
                    # 直接用数据库中所有提交记录驱动催办逻辑
                    ready_to_apply = submitted_df.copy()
                    if True:  # 保持代码缩进结构不变
                        
                        # 新增：自定义催办文案配置区
                        with st.expander("📝 点击配置【转正申请提醒】文案 (支持 Markdown)", expanded=True):
                            remind_msg_template = st.text_area(
                                "催办提醒文案：",
                                value=st.session_state.get("tpl_remind", DEFAULT_REMIND_TEMPLATE),
                                height=150,
                                help="支持变量：{姓名}。支持 Markdown 语法（如 **加粗**）。",
                                key="input_tpl_remind"
                            )
                            remind_img_file = st.file_uploader("📎 附加图片（选填）", type=["png", "jpg", "jpeg", "gif"], key="remind_img_file")
                        
                        st.markdown("<br>", unsafe_allow_html=True)
                        
                        # 遍历已提交的员工，提供“一键催办”按钮
                        for index, row in ready_to_apply.iterrows():
                            col_info, col_btn = st.columns([7, 3])
                            
                            is_reminded = row.get('是否已催办', 0) == 1
                            remind_info = f" | <span style='color:#FF9900;'>已于 {row['催办时间']} 催办</span>" if is_reminded else ""
                            
                            with col_info:
                                # 调整间距，使其与右侧按钮水平居中，并优化名字和协作方颜色的显示
                                st.markdown(f"<div style='margin-top: 8px; font-size: 15px;'><b>{row['姓名']}</b> (工号: {row['工号']}) | 协作方: <span style='color: #28a745; font-weight: 500;'>{row['协作方名单']}</span> | 提交于: {row['最新提交时间']}{remind_info}</div>", unsafe_allow_html=True)
                            with col_btn:
                                if is_reminded:
                                    st.button("✅ 已发送转正提醒", key=f"remind_{row['工号']}", disabled=True, use_container_width=True)
                                else:
                                    if st.button(f"🔔 发送转正提醒", key=f"remind_{row['工号']}", use_container_width=True):
                                        final_remind_msg = make_links_clickable(
                                            remind_msg_template.replace("{姓名}", str(row['姓名']))
                                        )
                                        # 本地测试阶段不附加图片（云部署后可加）
                                        job_no = str(row['工号']).strip()

                                        with st.spinner(f"正在向 {row['姓名']} 发送提醒..."):
                                            try:
                                                token = get_access_token()
                                                job_map = build_jobnumber_userid_map(token)
                                                userid = get_userid_by_jobnumber(job_no, job_map)

                                                if userid is None:
                                                    st.warning(f"⚠️ 未在钉钉通讯录中找到工号 {job_no} 对应的员工，消息未发送。")
                                                else:
                                                    result = send_work_notification([userid], "转正申请提醒", final_remind_msg, token)
                                                    if result.get("errcode") == 0:
                                                        mark_as_reminded(row['工号'])
                                                        if st.session_state.get("hrbp_name"):
                                                            save_hrbp_templates(st.session_state["hrbp_name"], {
                                                                "template_a": st.session_state.get("tpl_a", DEFAULT_TEMPLATE_A),
                                                                "template_b": st.session_state.get("tpl_b", DEFAULT_TEMPLATE_B),
                                                                "template_remind": remind_msg_template,
                                                                "path_a_levels": st.session_state.get("tpl_levels", DEFAULT_PATH_A_LEVELS),
                                                            })
                                                        st.toast(f"✅ 已成功向 {row['姓名']} 发送钉钉提醒！", icon="✅")
                                                        st.rerun()
                                                    else:
                                                        st.error(f"❌ 发送失败：{result.get('errmsg')}")
                                            except Exception as e:
                                                st.error(f"❌ 发送出错：{e}")

            else:
                st.balloons()
                st.success(f"👍 太棒了！未来 {range_desc} 没有任何员工试用期到期，您可以休息一下啦。")
            
    except Exception as e:
        st.error(f"❌ 处理数据时发生错误：{e}")