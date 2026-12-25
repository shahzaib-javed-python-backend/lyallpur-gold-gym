import hmac
import json
from datetime import timedelta

import requests
from django.conf import settings
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth import authenticate
from django.contrib.auth import login as auth_login
from django.contrib.auth import logout as auth_logout
from django.db.models import ProtectedError
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from .models import Enquiry, Equipment, GymPlan, Member


HEALTH_KEYWORDS = (
    'injur',
    'pain',
    'heart',
    'pregnan',
    'medicat',
    'medicine',
    'meds',
)


def _has_valid_api_key(request):
    """Return True only when the request X-API-KEY matches the configured key."""
    provided = request.headers.get('X-API-KEY') or ''
    expected = settings.GYM_INTERNAL_API_KEY or ''
    if not expected:
        return False
    return hmac.compare_digest(provided, expected)


def _requires_human(message):
    text = (message or '').lower()
    return any(keyword in text for keyword in HEALTH_KEYWORDS)


def trigger_n8n_enquiry_webhook(enquiry):
    """Send a sanitized new enquiry to n8n without blocking or crashing Django.

    Applies the GUARDRAILS.md input limits (name <= 100, message <= 500),
    sets ``requires_human`` from health keywords, and swallows network errors
    so an n8n outage never breaks the web request.
    """
    message = (enquiry.message or '').strip()[:500]
    payload = {
        'enquiry_id': enquiry.id,
        'name': (enquiry.name or '').strip()[:100],
        'email': (enquiry.email or '').strip()[:254],
        'phone': (enquiry.phone or '').strip()[:20],
        'age': enquiry.age,
        'gender': (enquiry.gender or '').strip()[:20],
        'message': message,
        'status': enquiry.status,
        'created_at': enquiry.created_at.isoformat() if enquiry.created_at else None,
        'requires_human': _requires_human(message),
    }
    try:
        requests.post(settings.N8N_ENQUIRY_WEBHOOK_URL, json=payload, timeout=3)
    except Exception:
        pass


def api_plans_list(request):
    """Return all gym plans as JSON for n8n (requires X-API-KEY header).

    HTTP 200 with ``{"plans": [...]}`` on success, HTTP 401 when the API key
    is missing or invalid.
    """
    if not _has_valid_api_key(request):
        return JsonResponse({'error': 'Unauthorized'}, status=401)
    plans = [
        {
            'id': plan.id,
            'name': plan.name,
            'duration_months': plan.duration_months,
            'price': str(plan.price),
            'description': plan.description,
            'is_active': plan.is_active,
            'created_at': plan.created_at.isoformat() if plan.created_at else None,
        }
        for plan in GymPlan.objects.all()
    ]
    return JsonResponse({'plans': plans})


def api_expiring_members(request):
    """Return members expiring in the next 3 days as JSON for n8n.

    Requires a valid X-API-KEY header. Returns HTTP 200 with
    ``{"members": [...]}`` or HTTP 401 when the API key is invalid.
    """
    if not _has_valid_api_key(request):
        return JsonResponse({'error': 'Unauthorized'}, status=401)
    today = timezone.localdate()
    until = today + timedelta(days=3)
    members = Member.objects.select_related('plan').filter(
        expiry_date__gte=today,
        expiry_date__lte=until,
    )
    data = [
        {
            'id': member.id,
            'name': member.name,
            'email': member.email,
            'phone': member.phone,
            'plan': member.plan.name if member.plan else None,
            'expiry_date': member.expiry_date.isoformat(),
            'status': member.status,
        }
        for member in members
    ]
    return JsonResponse({'members': data})


@csrf_exempt
def api_enquiry_ai_update(request):
    """Push AI lead score, reply, and escalation flag into a Django enquiry.

    Protected by the X-API-KEY header (HTTP 401 on failure). Accepts POST
    JSON: ``{"enquiry_id": int, "lead_score": str, "ai_reply": str,
    "requires_human": bool}``. Strings are trimmed and truncated per
    GUARDRAILS.md (lead_score <= 20 chars, ai_reply <= 1500 chars).

    Responses: 200 ``{"status": "updated"}``, 400 invalid JSON, enquiry_id
    or payload, 401 unauthorized, 404 enquiry not found.
    """
    if request.method != 'POST':
        return JsonResponse({'error': 'Method not allowed'}, status=405)
    if not _has_valid_api_key(request):
        return JsonResponse({'error': 'Unauthorized'}, status=401)
    try:
        body = request.body.decode('utf-8') or '{}'
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({'error': 'Invalid JSON'}, status=400)
    if not isinstance(payload, dict):
        return JsonResponse({'error': 'Invalid payload'}, status=400)

    enquiry_id = payload.get('enquiry_id')
    try:
        enquiry_id = int(enquiry_id)
    except (TypeError, ValueError):
        return JsonResponse({'error': 'Invalid enquiry_id'}, status=400)

    try:
        enquiry = Enquiry.objects.get(id=enquiry_id)
    except Enquiry.DoesNotExist:
        return JsonResponse({'error': 'Not found'}, status=404)

    lead_score = payload.get('lead_score')
    if lead_score is not None:
        enquiry.lead_score = str(lead_score).strip()[:20]
    ai_reply = payload.get('ai_reply')
    if ai_reply is not None:
        enquiry.ai_reply = str(ai_reply).strip()[:1500]
    requires_human = payload.get('requires_human')
    if requires_human is not None:
        if isinstance(requires_human, str):
            enquiry.requires_human = requires_human.strip().lower() in ('true', '1', 'yes')
        else:
            enquiry.requires_human = bool(requires_human)
    enquiry.save(update_fields=['lead_score', 'ai_reply', 'requires_human'])
    return JsonResponse({'status': 'updated'})


# Create your views here.
@staff_member_required(login_url='admin_login')
def index(request):
    stats = {
        'enquiries_count': Enquiry.objects.count(),
        'equipment_count': Equipment.objects.count(),
        'plans_count': GymPlan.objects.count(),
        'members_count': Member.objects.count(),
    }
    return render(request, 'index.html', stats)


def about(request):
    return render(request, 'about.html')


def contact(request):
    hours = [
        {'day': 'Friday', 'sessions': ['6:30 AM - 9:00 AM', '5:30 PM - 11:00 PM']},
        {'day': 'Saturday', 'sessions': ['6:30 AM - 9:00 AM', '5:30 PM - 11:00 PM']},
        {'day': 'Sunday', 'sessions': [], 'closed': True},
        {'day': 'Monday (Iqbal Day)', 'day_key': 'Monday', 'sessions': ['6:30 AM - 9:00 AM', '5:30 PM - 11:00 PM']},
        {'day': 'Tuesday', 'sessions': ['6:30 AM - 9:00 AM', '5:30 PM - 11:00 PM']},
        {'day': 'Wednesday', 'sessions': ['6:30 AM - 9:00 AM', '5:30 PM - 11:00 PM']},
        {'day': 'Thursday', 'sessions': ['6:30 AM - 9:00 AM', '5:30 PM - 11:00 PM']},
    ]
    today = timezone.localtime().strftime('%A')
    return render(request, 'contact.html', {'hours': hours, 'today': today})


def admin_login(request):
    if request.user.is_authenticated and request.user.is_staff:
        return redirect('index')

    if request.method == 'POST':
        username = request.POST.get('uname', '').strip()
        password = request.POST.get('pwd', '')
        user = authenticate(request, username=username, password=password)

        if user is not None and user.is_staff:
            auth_login(request, user)
            return redirect('index')

        return render(request, 'login.html', {'error': 'Invalid username or password.'})

    return render(request, 'login.html')


def admin_logout(request):
    auth_logout(request)
    return redirect('admin_login')


@staff_member_required(login_url='admin_login')
def enquiry_add(request):
    if request.method == 'POST':
        enquiry = Enquiry.objects.create(
            name=request.POST.get('name', '').strip(),
            email=request.POST.get('email', '').strip(),
            phone=request.POST.get('phone', '').strip(),
            age=request.POST.get('age') or None,
            gender=request.POST.get('gender', '').strip(),
            message=request.POST.get('message', '').strip(),
        )
        trigger_n8n_enquiry_webhook(enquiry)
        return redirect('enquiry_list')
    return render(request, 'enquiry_form.html')


@staff_member_required(login_url='admin_login')
def enquiry_list(request):
    return render(request, 'enquiry_list.html', {'enquiries': Enquiry.objects.all()})


@staff_member_required(login_url='admin_login')
def enquiry_delete(request, enquiry_id):
    if request.method == 'POST':
        enquiry = get_object_or_404(Enquiry, id=enquiry_id)
        enquiry.delete()
    return redirect('enquiry_list')


@staff_member_required(login_url='admin_login')
def plan_add(request):
    if request.method == 'POST':
        GymPlan.objects.create(
            name=request.POST.get('name', '').strip(),
            duration_months=request.POST.get('duration_months', 0),
            price=request.POST.get('price', 0),
            description=request.POST.get('description', '').strip(),
        )
        return redirect('plan_list')
    return render(request, 'plan_form.html')


@staff_member_required(login_url='admin_login')
def plan_list(request):
    return render(request, 'plan_list.html', {'plans': GymPlan.objects.all()})


@staff_member_required(login_url='admin_login')
def plan_delete(request, plan_id):
    if request.method == 'POST':
        plan = get_object_or_404(GymPlan, id=plan_id)
        try:
            plan.delete()
            messages.success(request, 'Plan deleted successfully.')
        except ProtectedError:
            messages.error(request, 'This plan cannot be deleted while members are using it.')
    return redirect('plan_list')


@staff_member_required(login_url='admin_login')
def equipment_add(request):
    if request.method == 'POST':
        Equipment.objects.create(
            name=request.POST.get('name', '').strip(),
            price=request.POST.get('price') or 0,
            quantity=request.POST.get('quantity', 1),
            unit=request.POST.get('unit', 'Piece').strip(),
            purchase_date=request.POST.get('purchase_date') or None,
            description=request.POST.get('description', '').strip(),
            condition=request.POST.get('condition', 'Good').strip(),
        )
        return redirect('equipment_list')
    return render(request, 'equipment_form.html')


@staff_member_required(login_url='admin_login')
def equipment_list(request):
    return render(request, 'equipment_list.html', {'equipment': Equipment.objects.all()})


@staff_member_required(login_url='admin_login')
def equipment_delete(request, equipment_id):
    if request.method == 'POST':
        equipment = get_object_or_404(Equipment, id=equipment_id)
        equipment.delete()
        messages.success(request, 'Equipment deleted successfully.')
    return redirect('equipment_list')


@staff_member_required(login_url='admin_login')
def member_add(request):
    plans = GymPlan.objects.filter(is_active=True)
    if request.method == 'POST':
        Member.objects.create(
            name=request.POST.get('name', '').strip(),
            phone=request.POST.get('phone', '').strip(),
            email=request.POST.get('email', '').strip(),
            age=request.POST.get('age') or None,
            gender=request.POST.get('gender', '').strip(),
            plan_id=request.POST.get('plan') or None,
            join_date=request.POST.get('join_date') or timezone.localdate(),
            expiry_date=request.POST.get('expiry_date') or None,
            initial_amount=request.POST.get('initial_amount') or 0,
        )
        return redirect('member_list')
    return render(request, 'member_form.html', {'plans': plans})


@staff_member_required(login_url='admin_login')
def member_list(request):
    members = Member.objects.select_related('plan').all()
    return render(request, 'member_list.html', {'members': members})


@staff_member_required(login_url='admin_login')
def member_delete(request, member_id):
    if request.method == 'POST':
        member = get_object_or_404(Member, id=member_id)
        member.delete()
        messages.success(request, 'Member deleted successfully.')
    return redirect('member_list')