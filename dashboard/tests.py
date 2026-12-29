from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from core.models import Company, CompanyMembership

class CompanyIsolationViewTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(username="alice", password="test-password-123")
        self.other = User.objects.create_user(username="bob", password="test-password-123")
        self.visible = Company.objects.create(code="A1", name="Visible Co", country="BE", base_currency="EUR")
        self.hidden = Company.objects.create(code="B1", name="Hidden Co", country="BE", base_currency="EUR")
        CompanyMembership.objects.create(company=self.visible, user=self.user, role=CompanyMembership.VIEWER)
        CompanyMembership.objects.create(company=self.hidden, user=self.other, role=CompanyMembership.OWNER)

    def test_user_sees_only_member_companies(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("dashboard:companies"))
        self.assertContains(response, "Visible Co")
        self.assertNotContains(response, "Hidden Co")

    def test_anonymous_user_is_redirected_to_login(self):
        response = self.client.get(reverse("dashboard:companies"))
        self.assertEqual(response.status_code, 302)
