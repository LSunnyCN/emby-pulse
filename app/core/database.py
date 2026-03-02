import sqlite3
import os
from app.core.config import cfg, DB_PATH

# 🔥 全局变量：存储 PlaybackActivity 表的列名映射
# 用于自动适配不同版本的 Playback Reporting 插件
COLUMN_MAP = {}
TABLE_EXISTS = False

def detect_playback_table_schema():
    """
    🔥 自动检测 Playback Reporting 插件数据库结构
    兼容 Emby 4.9.x 各版本可能的表结构变化
    """
    global COLUMN_MAP, TABLE_EXISTS
    
    if not os.path.exists(DB_PATH):
        print(f"⚠️ Playback DB not found: {DB_PATH}")
        return False
    
    try:
        conn = sqlite3.connect(DB_PATH, timeout=10.0)
        cur = conn.cursor()
        
        # 1. 检查表是否存在
        cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='PlaybackActivity'")
        if not cur.fetchone():
            print("⚠️ PlaybackActivity table not found in database")
            conn.close()
            TABLE_EXISTS = False
            return False
        
        TABLE_EXISTS = True
        
        # 2. 获取表结构
        cur.execute("PRAGMA table_info(PlaybackActivity)")
        columns = [row[1] for row in cur.fetchall()]
        conn.close()
        
        # 3. 构建列名映射 (标准名 -> 实际列名)
        # 标准名使用 PascalCase，检测实际数据库使用的命名
        standard_columns = [
            'UserId', 'DateCreated', 'ItemId', 'ItemName', 'ItemType',
            'PlayDuration', 'DeviceName', 'ClientName', 'PlayMethod'
        ]
        
        for std_col in standard_columns:
            if std_col in columns:
                COLUMN_MAP[std_col] = std_col
            elif std_col.lower() in [c.lower() for c in columns]:
                # 找到大小写不敏感匹配
                for col in columns:
                    if col.lower() == std_col.lower():
                        COLUMN_MAP[std_col] = col
                        break
            else:
                # 尝试 snake_case 匹配
                snake = ''.join(['_' + c.lower() if c.isupper() else c for c in std_col]).lstrip('_')
                if snake in columns:
                    COLUMN_MAP[std_col] = snake
                    
        print(f"✅ PlaybackActivity schema detected: {len(COLUMN_MAP)} columns mapped")
        print(f"   Columns: {list(COLUMN_MAP.keys())}")
        return True
        
    except Exception as e:
        print(f"❌ Schema detection error: {e}")
        return False

def get_column(name):
    """获取实际的列名"""
    return COLUMN_MAP.get(name, name)

def check_table_ready():
    """检查 PlaybackActivity 表是否可用"""
    global TABLE_EXISTS
    if not TABLE_EXISTS:
        detect_playback_table_schema()
    return TABLE_EXISTS

def init_db():
    # 确保数据库目录存在
    db_dir = os.path.dirname(DB_PATH)
    if not os.path.exists(db_dir):
        try:
            os.makedirs(db_dir, exist_ok=True)
        except: pass

    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        
        # 1. 只初始化机器人专属配置表 (不碰插件的表)
        c.execute('''CREATE TABLE IF NOT EXISTS users_meta (
                        user_id TEXT PRIMARY KEY,
                        expire_date TEXT,
                        note TEXT,
                        created_at TEXT
                    )''')
        
        # 2. 🔥 新增/更新：邀请码表 (加入 template_user_id)
        c.execute('''CREATE TABLE IF NOT EXISTS invitations (
                        code TEXT PRIMARY KEY,
                        days INTEGER,        -- 有效期天数 (-1为永久)
                        used_count INTEGER DEFAULT 0,
                        max_uses INTEGER DEFAULT 1,
                        created_at TEXT,
                        template_user_id TEXT -- 🔥 绑定的权限模板用户
                    )''')
        
        # 🔥 兼容老版本数据库：尝试追加列 (如果列已存在会抛异常，忽略即可)
        try:
            c.execute("ALTER TABLE invitations ADD COLUMN template_user_id TEXT")
        except:
            pass

        # 3. 🔥 新增：追剧日历本地缓存表
        c.execute('''CREATE TABLE IF NOT EXISTS tv_calendar_cache (
                        id TEXT PRIMARY KEY,       -- 组合主键: seriesId_season_episode
                        series_id TEXT,            -- Emby 剧集 ID，用于 Webhook 联动
                        season INTEGER,
                        episode INTEGER,
                        air_date TEXT,             -- 播出日期 (YYYY-MM-DD)
                        status TEXT,               -- 红绿灯状态: ready/missing/upcoming/today
                        data_json TEXT             -- 完整数据的 JSON 文本
                    )''')

        conn.commit()
        conn.close()
        print("✅ Database initialized (Plugin Read-Only Mode).")
    except Exception as e: 
        print(f"❌ DB Init Error: {e}")

def query_db(query, args=(), one=False):
    """
    执行数据库查询
    🔥 首次调用时自动检测 PlaybackActivity 表结构
    """
    global TABLE_EXISTS
    
    if not os.path.exists(DB_PATH): 
        return None
    
    # 首次查询时检测表结构
    if not TABLE_EXISTS and 'PlaybackActivity' in query:
        detect_playback_table_schema()
        if not TABLE_EXISTS:
            print(f"⚠️ PlaybackActivity table not ready, query skipped")
            return [] if not one else None
    
    try:
        conn = sqlite3.connect(DB_PATH, timeout=20.0)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute(query, args)
        if query.strip().upper().startswith("SELECT"):
            rv = cur.fetchall()
            conn.close()
            return (rv[0] if rv else None) if one else rv
        else:
            conn.commit()
            conn.close()
            return True
    except Exception as e: 
        print(f"SQL Error: {e} | Query: {query[:100]}")
        return None

def get_base_filter(user_id_filter):
    """
    构建基础过滤条件
    🔥 自动使用检测到的列名
    """
    where = "WHERE 1=1"
    params = []
    
    # 获取实际的 UserId 列名
    user_id_col = get_column('UserId')
    
    if user_id_filter and user_id_filter != 'all':
        where += f" AND {user_id_col} = ?"
        params.append(user_id_filter)
    
    # 隐藏用户过滤
    hidden = cfg.get("hidden_users")
    if (not user_id_filter or user_id_filter == 'all') and hidden and len(hidden) > 0:
        placeholders = ','.join(['?'] * len(hidden))
        where += f" AND {user_id_col} NOT IN ({placeholders})"
        params.extend(hidden)
        
    return where, params