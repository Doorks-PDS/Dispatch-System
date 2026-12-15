"""Create a login and its employee record as one retryable admin action."""
from app.services.file_transaction import file_transaction
from app.services import login_guard
from fastapi import HTTPException


def provision(req, payload):
    employees=req.app.state.employees_store
    users=req.app.state.users_store
    actor=req.state.auth_user["id"]
    username=payload.username.strip()
    name=payload.name.strip()
    if not username or not name or not payload.pin.isascii() or not payload.pin.isdigit() or len(payload.pin)!=4:
        raise HTTPException(422,"Enter the employee name, username and four-digit PIN.")
    login_guard.password_policy(payload.password)
    key=str(payload.request_id)
    details=dict(name=name,username=username,email=payload.email.strip(),role=payload.role,phone=payload.phone.strip(),address=payload.address.strip())
    with file_transaction(users.path),file_transaction(employees.path):
        employee=next((e for e in employees.list() if e.get("staff_intake_id")==key),None)
        if employee and (employee.get("intake_owner")!=actor or any(employee.get(k)!=v for k,v in details.items())):
            raise HTTPException(409,"This intake changed. Review the existing employee.")
        user=next((u for u in users.list_users() if u["username"].casefold()==username.casefold()),None)
        if user and (not employee or user["id"]!=employee.get("login_user_id")):
            raise HTTPException(409,"That username already belongs to an employee.")
        if employee and employee.get("intake_complete"):
            return {"ok":True,"id":employee["id"]}
        if not employee:
            if any(e["name"].strip().casefold()==name.casefold() for e in employees.list()):
                raise HTTPException(409,"An employee with this name exists. Review their profile.")
            import uuid
            employee=employees.create({**details,"login_user_id":uuid.uuid4().hex,"staff_intake_id":key,"intake_owner":actor})
        if not user:
            users.create_user(username=username,name=name,email=details["email"],role=payload.role,password=payload.password,
                              pin=payload.pin,active=True,user_id=employee["login_user_id"])
        employees.update(employee["id"],{"intake_complete":True})
        return {"ok":True,"id":employee["id"]}
