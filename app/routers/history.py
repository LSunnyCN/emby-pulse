from fastapi import APIRouter
from typing import Optional
from app.core.database import query_db, get_column, check_table_ready
from app.core.config import cfg
import requests
import math

router = APIRouter()

# --- 内部工具：获取用户映射 ---
def get_user_map_local():
    user_map = {}
    key = cfg.get("emby_api_key")
    host = cfg.get("emby_host")
    if key and host:
        try:
            res = requests.get(f"{host}/emby/Users?api_key={key}", timeout=2)
            if res.status_code == 200:
                for u in res.json(): 
                    user_map[u['Id']] = u['Name']
        except: 
            pass
    return user_map

@router.get("/api/history/list")
def api_get_history(
    page: int = 1, 
    limit: int = 20, 
    user_id: Optional[str] = None, 
    keyword: Optional[str] = None
):
    try:
        # 🔥 检查 PlaybackActivity 表是否可用
        if not check_table_ready():
            return {"status": "success", "data": [], "pagination": {"page": 1, "limit": limit, "total": 0, "total_pages": 0}}
        
        # 获取动态列名
        user_col = get_column('UserId')
        date_col = get_column('DateCreated')
        item_id_col = get_column('ItemId')
        item_name_col = get_column('ItemName')
        item_type_col = get_column('ItemType')
        duration_col = get_column('PlayDuration')
        device_col = get_column('DeviceName')
        client_col = get_column('ClientName')
        
        # 1. 构建查询条件
        where_clauses = []
        params = []
        
        # 排除隐藏用户
        hidden_users = cfg.get("hidden_users") or []
        if hidden_users:
            placeholders = ','.join(['?'] * len(hidden_users))
            where_clauses.append(f"{user_col} NOT IN ({placeholders})")
            params.extend(hidden_users)

        if user_id and user_id != 'all':
            where_clauses.append(f"{user_col} = ?")
            params.append(user_id)
            
        if keyword:
            where_clauses.append(f"{item_name_col} LIKE ?")
            params.append(f"%{keyword}%")

        where_sql = " WHERE " + " AND ".join(where_clauses) if where_clauses else ""

        # 2. 获取总条数
        count_sql = f"SELECT COUNT(*) as c FROM PlaybackActivity{where_sql}"
        count_res = query_db(count_sql, params)
        total = count_res[0]['c'] if count_res and len(count_res) > 0 else 0
        total_pages = math.ceil(total / limit) if total > 0 else 0

        # 3. 获取分页数据
        offset = (page - 1) * limit
        
        # 🔥 使用动态列名
        data_sql = f"""
            SELECT {date_col} as DateCreated, {user_col} as UserId, {item_id_col} as ItemId, 
                   {item_name_col} as ItemName, {item_type_col} as ItemType, 
                   {duration_col} as PlayDuration, {device_col} as DeviceName, {client_col} as ClientName
            FROM PlaybackActivity
            {where_sql}
            ORDER BY {date_col} DESC 
            LIMIT ? OFFSET ?
        """
        params.extend([limit, offset])
        rows = query_db(data_sql, params)

        # 4. 数据格式化
        user_map = get_user_map_local()
        result = []
        if rows:
            for row in rows:
                item = dict(row)
                item['UserName'] = user_map.get(item['UserId'], "未知用户")
                
                # 格式化时长
                seconds = item.get('PlayDuration') or 0
                if seconds < 60:
                    item['DurationStr'] = f"{seconds}秒"
                elif seconds < 3600:
                    item['DurationStr'] = f"{round(seconds/60)}分钟"
                else:
                    item['DurationStr'] = f"{round(seconds/3600, 1)}小时"
                
                # 简单的日期格式化
                try:
                    item['DateStr'] = item['DateCreated'].replace('T', ' ')[:16]
                except:
                    item['DateStr'] = item['DateCreated']
                    
                result.append(item)

        return {
            "status": "success", 
            "data": result, 
            "pagination": {
                "page": page,
                "limit": limit,
                "total": total,
                "total_pages": total_pages
            }
        }
    except Exception as e:
        print(f"⚠️ History Error: {e}")
        return {"status": "error", "message": str(e), "data": []}