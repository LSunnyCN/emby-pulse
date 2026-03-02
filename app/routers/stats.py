from fastapi import APIRouter
from typing import Optional
from app.core.config import cfg
from app.core.database import query_db, get_base_filter, get_column, check_table_ready
import requests

router = APIRouter()

# --- 内部工具函数：获取第一个有效用户的ID (优先管理员) ---
def get_admin_user_id():
    key = cfg.get("emby_api_key")
    host = cfg.get("emby_host")
    if key and host:
        try:
            # 获取用户列表
            res = requests.get(f"{host}/emby/Users?api_key={key}", timeout=5)
            if res.status_code == 200:
                users = res.json()
                # 优先找管理员
                for u in users:
                    if u.get("Policy", {}).get("IsAdministrator"):
                        return u['Id']
                # 没有管理员则返回第一个用户
                if users:
                    return users[0]['Id']
        except: 
            pass
    return None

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

@router.get("/api/stats/dashboard")
def api_dashboard(user_id: Optional[str] = None):
    try:
        # 🔥 检查 PlaybackActivity 表是否可用
        if not check_table_ready():
            return {"status": "success", "data": {
                "total_plays": 0, "active_users": 0, "total_duration": 0,
                "library": {"movie": 0, "series": 0, "episode": 0}
            }}
        
        where, params = get_base_filter(user_id)
        
        # 🔥 使用动态列名
        user_id_col = get_column('UserId')
        date_col = get_column('DateCreated')
        duration_col = get_column('PlayDuration')
        
        # 🔥 修复：添加空值检查,兼容 Emby 4.9.3.0
        plays_result = query_db(f"SELECT COUNT(*) as c FROM PlaybackActivity {where}", params)
        plays = plays_result[0]['c'] if plays_result and len(plays_result) > 0 else 0
        
        users_result = query_db(f"SELECT COUNT(DISTINCT {user_id_col}) as c FROM PlaybackActivity {where} AND {date_col} > date('now', '-30 days')", params)
        users = users_result[0]['c'] if users_result and len(users_result) > 0 else 0
        
        dur_result = query_db(f"SELECT SUM({duration_col}) as c FROM PlaybackActivity {where}", params)
        dur = (dur_result[0]['c'] if dur_result and len(dur_result) > 0 and dur_result[0]['c'] else 0) or 0
        
        base = {"total_plays": plays, "active_users": users, "total_duration": dur}
        lib = {"movie": 0, "series": 0, "episode": 0}
        
        key = cfg.get("emby_api_key")
        host = cfg.get("emby_host")
        if key and host:
            try:
                res = requests.get(f"{host}/emby/Items/Counts?api_key={key}", timeout=5)
                if res.status_code == 200:
                    d = res.json()
                    lib = {
                        "movie": d.get("MovieCount", 0), 
                        "series": d.get("SeriesCount", 0), 
                        "episode": d.get("EpisodeCount", 0)
                    }
            except Exception as e: 
                print(f"⚠️ Dashboard Emby API Error: {e}")
                
        return {"status": "success", "data": {**base, "library": lib}}
    except Exception as e: 
        print(f"⚠️ Dashboard DB Error: {e}")
        return {"status": "error", "data": {"total_plays":0, "library": {}}}

# 🔥 新增接口：获取媒体库列表 (Views)
@router.get("/api/stats/libraries")
def api_get_libraries():
    key = cfg.get("emby_api_key")
    host = cfg.get("emby_host")
    if not key or not host: return {"status": "error", "data": []}
    
    try:
        user_id = get_admin_user_id()
        if not user_id: return {"status": "error", "data": []}
        
        url = f"{host}/emby/Users/{user_id}/Views?api_key={key}"
        res = requests.get(url, timeout=10)
        
        if res.status_code == 200:
            items = res.json().get("Items", [])
            data = []
            for item in items:
                data.append({
                    "Id": item.get("Id"),
                    "Name": item.get("Name"),
                    "CollectionType": item.get("CollectionType", "unknown"),
                    "Type": item.get("Type")
                })
            return {"status": "success", "data": data}
    except Exception as e:
        print(f"Libraries API Error: {e}")
        
    return {"status": "error", "data": []}

@router.get("/api/stats/recent")
def api_recent_activity(user_id: Optional[str] = None):
    try:
        if not check_table_ready():
            return {"status": "success", "data": []}
            
        where, params = get_base_filter(user_id)
        # 🔥 使用动态列名
        date_col = get_column('DateCreated')
        user_col = get_column('UserId')
        item_id_col = get_column('ItemId')
        item_name_col = get_column('ItemName')
        item_type_col = get_column('ItemType')
        
        # 获取最近 50 条，前端只显示前 10 条
        results = query_db(f"SELECT {date_col} as DateCreated, {user_col} as UserId, {item_id_col} as ItemId, {item_name_col} as ItemName, {item_type_col} as ItemType FROM PlaybackActivity {where} ORDER BY {date_col} DESC LIMIT 50", params)
        
        if not results: 
            return {"status": "success", "data": []}
            
        user_map = get_user_map_local()
        data = []
        for row in results:
            item = dict(row)
            item['UserName'] = user_map.get(item['UserId'], "User")
            item['DisplayName'] = item['ItemName']
            data.append(item)
            
        return {"status": "success", "data": data}
    except Exception as e: 
        print(f"⚠️ Recent Activity Error: {e}")
        return {"status": "error", "data": []}

# 🔥 核心接口：获取最近入库 (使用 Users/Latest)
@router.get("/api/stats/latest")
def api_latest_media(limit: int = 10):
    key = cfg.get("emby_api_key")
    host = cfg.get("emby_host")
    if not key or not host: return {"status": "error", "data": []}
    
    try:
        # 1. 获取执行查询的用户身份
        user_id = get_admin_user_id()
        if not user_id:
            return {"status": "error", "data": []}

        # 2. 构造 Emby 官方推荐的 Latest 接口
        url = f"{host}/emby/Users/{user_id}/Items/Latest"
        
        # 3. 参数配置
        params = {
            "Limit": 30,             # 多取一点用于过滤
            "MediaTypes": "Video",   # 只看视频
            "Fields": "ProductionYear,CommunityRating,Path",
            "api_key": key
        }
        
        res = requests.get(url, params=params, timeout=15)
        
        if res.status_code == 200:
            raw_items = res.json()
            data = []
            
            # 4. 数据清洗
            for item in raw_items:
                if len(data) >= limit: break
                
                # 只保留 电影 和 剧集
                if item.get("Type") not in ["Movie", "Series"]:
                    continue
                    
                data.append({
                    "Id": item.get("Id"),
                    "Name": item.get("Name"),
                    "SeriesName": item.get("SeriesName", ""), 
                    "Year": item.get("ProductionYear"),
                    "Rating": item.get("CommunityRating"),
                    "Type": item.get("Type"),
                    "DateCreated": item.get("DateCreated")
                })
            return {"status": "success", "data": data}
            
    except Exception as e:
        print(f"Latest API Error: {e}")
        
    return {"status": "error", "data": []}

# 🔥 核心修复：路径改为 /api/stats/live 以匹配前端请求
@router.get("/api/stats/live")
def api_live_sessions():
    key = cfg.get("emby_api_key")
    host = cfg.get("emby_host")
    if not key: return {"status": "error"}
    try:
        res = requests.get(f"{host}/emby/Sessions?api_key={key}", timeout=5)
        if res.status_code == 200: 
            return {"status": "success", "data": [s for s in res.json() if s.get("NowPlayingItem")]}
    except Exception as e:
        print(f"❌ Live Sessions Error: {e}") # 增加报错打印，方便调试
    return {"status": "success", "data": []}

# 保留旧接口做兼容
@router.get("/api/live")
def api_live_sessions_legacy():
    return api_live_sessions()

@router.get("/api/stats/top_movies")
def api_top_movies(user_id: Optional[str] = None, category: str = 'all', sort_by: str = 'count'):
    try:
        if not check_table_ready():
            return {"status": "success", "data": []}
            
        where, params = get_base_filter(user_id)
        item_type_col = get_column('ItemType')
        item_name_col = get_column('ItemName')
        item_id_col = get_column('ItemId')
        duration_col = get_column('PlayDuration')
        
        if category == 'Movie': where += f" AND {item_type_col} = 'Movie'"
        elif category == 'Episode': where += f" AND {item_type_col} = 'Episode'"
        
        sql = f"SELECT {item_name_col} as ItemName, {item_id_col} as ItemId, {item_type_col} as ItemType, {duration_col} as PlayDuration FROM PlaybackActivity {where} LIMIT 5000"
        rows = query_db(sql, params)
        
        if not rows:
            return {"status": "success", "data": []}
        
        aggregated = {}
        for row in rows:
            clean = row['ItemName'].split(' - ')[0]
            if clean not in aggregated: 
                aggregated[clean] = {'ItemName': clean, 'ItemId': row['ItemId'], 'PlayCount': 0, 'TotalTime': 0}
            aggregated[clean]['PlayCount'] += 1
            aggregated[clean]['TotalTime'] += (row['PlayDuration'] or 0)
            aggregated[clean]['ItemId'] = row['ItemId']
            
        res = list(aggregated.values())
        res.sort(key=lambda x: x['TotalTime'] if sort_by == 'time' else x['PlayCount'], reverse=True)
        return {"status": "success", "data": res[:50]}
    except Exception as e:
        print(f"⚠️ Top Movies Error: {e}")
        return {"status": "error", "data": []}

@router.get("/api/stats/user_details")
def api_user_details(user_id: Optional[str] = None):
    try:
        if not check_table_ready():
            return {"status": "success", "data": {"hourly": {str(i).zfill(2): 0 for i in range(24)}, "devices": [], "logs": []}}
        
        where, params = get_base_filter(user_id)
        date_col = get_column('DateCreated')
        duration_col = get_column('PlayDuration')
        device_col = get_column('DeviceName')
        client_col = get_column('ClientName')
        item_name_col = get_column('ItemName')
        user_col = get_column('UserId')
        
        h_res = query_db(f"SELECT strftime('%H', {date_col}) as Hour, COUNT(*) as Plays FROM PlaybackActivity {where} GROUP BY Hour", params)
        h_data = {str(i).zfill(2): 0 for i in range(24)}
        if h_res:
            for r in h_res: h_data[r['Hour']] = r['Plays']
            
        d_res = query_db(f"SELECT COALESCE({device_col}, {client_col}, 'Unknown') as Device, COUNT(*) as Plays FROM PlaybackActivity {where} GROUP BY Device ORDER BY Plays DESC LIMIT 10", params)
        
        l_res = query_db(f"SELECT {date_col} as DateCreated, {item_name_col} as ItemName, {duration_col} as PlayDuration, COALESCE({device_col}, {client_col}) as Device, {user_col} as UserId FROM PlaybackActivity {where} ORDER BY {date_col} DESC LIMIT 100", params)
        u_map = get_user_map_local()
        logs = []
        if l_res:
            for r in l_res: 
                l = dict(r)
                l['UserName'] = u_map.get(l['UserId'], "User")
                logs.append(l)
                
        return {"status": "success", "data": {"hourly": h_data, "devices": [dict(r) for r in d_res] if d_res else [], "logs": logs}}
    except Exception as e: 
        print(f"⚠️ User Details Error: {e}")
        return {"status": "error", "data": {"hourly": {}, "devices": [], "logs": []}}

@router.get("/api/stats/chart")
@router.get("/api/stats/trend")
def api_chart_stats(user_id: Optional[str] = None, dimension: str = 'day'):
    try:
        if not check_table_ready():
            return {"status": "success", "data": {}}
        
        where, params = get_base_filter(user_id)
        date_col = get_column('DateCreated')
        duration_col = get_column('PlayDuration')
        
        if dimension == 'week':
            sql = f"SELECT strftime('%Y-%W', {date_col}) as Label, SUM({duration_col}) as Duration FROM PlaybackActivity {where} AND {date_col} > date('now', '-120 days') GROUP BY Label ORDER BY Label"
        elif dimension == 'month':
            sql = f"SELECT strftime('%Y-%m', {date_col}) as Label, SUM({duration_col}) as Duration FROM PlaybackActivity {where} AND {date_col} > date('now', '-365 days') GROUP BY Label ORDER BY Label"
        else:
            sql = f"SELECT date({date_col}) as Label, SUM({duration_col}) as Duration FROM PlaybackActivity {where} AND {date_col} > date('now', '-30 days') GROUP BY Label ORDER BY Label"

        results = query_db(sql, params)
        data = {}
        if results:
            for r in results: 
                if r['Duration']:
                    data[r['Label']] = int(r['Duration'])
        return {"status": "success", "data": data}
    except Exception as e: 
        print(f"⚠️ Chart Stats Error: {e}")
        return {"status": "error", "data": {}}

@router.get("/api/stats/poster_data")
def api_poster_data(user_id: Optional[str] = None, period: str = 'all'):
    try:
        if not check_table_ready():
            return {"status": "success", "data": {"plays": 0, "hours": 0, "server_plays": 0, "top_list": [], "tags": []}}
        
        where_base, params = get_base_filter(user_id)
        date_col = get_column('DateCreated')
        item_name_col = get_column('ItemName')
        item_id_col = get_column('ItemId')
        item_type_col = get_column('ItemType')
        duration_col = get_column('PlayDuration')
        
        date_filter = ""
        if period == 'week': date_filter = f" AND {date_col} > date('now', '-7 days')"
        elif period == 'month': date_filter = f" AND {date_col} > date('now', '-30 days')"
        server_res = query_db(f"SELECT COUNT(*) as Plays FROM PlaybackActivity {get_base_filter('all')[0]} {date_filter}", get_base_filter('all')[1])
        # 🔥 修复：添加空值检查
        server_plays = server_res[0]['Plays'] if server_res and len(server_res) > 0 else 0
        raw_sql = f"SELECT {item_name_col} as ItemName, {item_id_col} as ItemId, {item_type_col} as ItemType, {duration_col} as PlayDuration FROM PlaybackActivity {where_base + date_filter}"
        rows = query_db(raw_sql, params)
        total_plays = 0; total_duration = 0; aggregated = {} 
        if rows:
            for row in rows:
                total_plays += 1; dur = row['PlayDuration'] or 0; total_duration += dur; clean = row['ItemName'].split(' - ')[0]
                if clean not in aggregated: aggregated[clean] = {'ItemName': clean, 'ItemId': row['ItemId'], 'Count': 0, 'Duration': 0}
                aggregated[clean]['Count'] += 1; aggregated[clean]['Duration'] += dur; aggregated[clean]['ItemId'] = row['ItemId'] 
        top_list = list(aggregated.values()); top_list.sort(key=lambda x: x['Count'], reverse=True)
        return {"status": "success", "data": {"plays": total_plays, "hours": round(total_duration / 3600), "server_plays": server_plays, "top_list": top_list[:10], "tags": ["观影达人"]}}
    except Exception as e:
        print(f"⚠️ Poster Data Error: {e}")
        return {"status": "error", "data": {"plays": 0, "hours": 0}}

@router.get("/api/stats/top_users_list")
def api_top_users_list():
    try:
        if not check_table_ready():
            return {"status": "success", "data": []}
        
        user_col = get_column('UserId')
        duration_col = get_column('PlayDuration')
        
        res = query_db(f"SELECT {user_col} as UserId, COUNT(*) as Plays, SUM({duration_col}) as TotalTime FROM PlaybackActivity GROUP BY {user_col} ORDER BY TotalTime DESC LIMIT 10")
        if not res: return {"status": "success", "data": []}
        user_map = get_user_map_local()
        hidden = cfg.get("hidden_users") or []
        data = []
        for row in res:
            if row['UserId'] in hidden: continue
            u = dict(row)
            u['UserName'] = user_map.get(u['UserId'], f"User {str(u['UserId'])[:5]}")
            data.append(u)
            if len(data) >= 5: break
        return {"status": "success", "data": data}
    except Exception as e: 
        print(f"⚠️ Top Users Error: {e}")
        return {"status": "success", "data": []}

@router.get("/api/stats/badges")
def api_badges(user_id: Optional[str] = None):
    try:
        if not check_table_ready():
            return {"status": "success", "data": []}
        
        where, params = get_base_filter(user_id)
        date_col = get_column('DateCreated')
        duration_col = get_column('PlayDuration')
        
        badges = []
        night_res = query_db(f"SELECT COUNT(*) as c FROM PlaybackActivity {where} AND strftime('%H', {date_col}) BETWEEN '02' AND '05'", params)
        if night_res and len(night_res) > 0 and night_res[0]['c'] > 5: 
            badges.append({"id": "night", "name": "修仙党", "icon": "fa-moon", "color": "text-purple-500", "bg": "bg-purple-100", "desc": "深夜是灵魂最自由的时刻"})
        weekend_res = query_db(f"SELECT COUNT(*) as c FROM PlaybackActivity {where} AND strftime('%w', {date_col}) IN ('0', '6')", params)
        if weekend_res and len(weekend_res) > 0 and weekend_res[0]['c'] > 10: 
            badges.append({"id": "weekend", "name": "周末狂欢", "icon": "fa-champagne-glasses", "color": "text-pink-500", "bg": "bg-pink-100", "desc": "工作日唯唯诺诺，周末重拳出击"})
        dur_res = query_db(f"SELECT SUM({duration_col}) as d FROM PlaybackActivity {where}", params)
        if dur_res and len(dur_res) > 0 and dur_res[0]['d'] and dur_res[0]['d'] > 360000: 
            badges.append({"id": "liver", "name": "Emby肝帝", "icon": "fa-fire", "color": "text-red-500", "bg": "bg-red-100", "desc": "阅片无数"})
        return {"status": "success", "data": badges}
    except Exception as e:
        print(f"⚠️ Badges Error: {e}")
        return {"status": "success", "data": []}

@router.get("/api/stats/monthly_stats")
def api_monthly_stats(user_id: Optional[str] = None):
    try:
        if not check_table_ready():
            return {"status": "success", "data": {}}
        
        where_base, params = get_base_filter(user_id)
        date_col = get_column('DateCreated')
        duration_col = get_column('PlayDuration')
        
        where = where_base + f" AND {date_col} > date('now', '-12 months')"
        sql = f"SELECT strftime('%Y-%m', {date_col}) as Month, SUM({duration_col}) as Duration FROM PlaybackActivity {where} GROUP BY Month ORDER BY Month"
        results = query_db(sql, params)
        data = {}
        if results: 
            for r in results: 
                if r['Duration']:
                    data[r['Month']] = int(r['Duration'])
        return {"status": "success", "data": data}
    except Exception as e:
        print(f"⚠️ Monthly Stats Error: {e}")
        return {"status": "error", "data": {}}