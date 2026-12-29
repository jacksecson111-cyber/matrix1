from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from core.models import Company, CompanyMembership

@login_required
def home(request):
    memberships = CompanyMembership.objects.filter(user=request.user, is_active=True).select_related("company")
    companies = Company.objects.filter(is_active=True) if request.user.is_superuser else Company.objects.filter(
        memberships__user=request.user, memberships__is_active=True, is_active=True
    ).distinct()
    return render(request, "dashboard/home.html", {
        "companies": companies,
        "membership_count": memberships.count(),
    })

@login_required
def companies(request):
    queryset = Company.objects.filter(is_active=True)
    if not request.user.is_superuser:
        queryset = queryset.filter(memberships__user=request.user, memberships__is_active=True)
    return render(request, "dashboard/companies.html", {"companies": queryset.distinct()})
