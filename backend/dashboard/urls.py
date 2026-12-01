from django.urls import path

from . import views

urlpatterns = [
    path('summary', views.DashboardSummaryView.as_view(), name='dashboard-summary'),
    path('monthly-collection', views.MonthlyCollectionView.as_view(), name='dashboard-monthly-collection'),
    path('monthly-customers', views.MonthlyCustomersView.as_view(), name='dashboard-monthly-customers'),
    path('broker-summary', views.BrokerDashboardSummaryView.as_view(), name='dashboard-broker-summary'),
    path('broker-monthly-collection', views.BrokerMonthlyCollectionView.as_view(), name='dashboard-broker-monthly-collection'),
    path('broker-monthly-customers', views.BrokerMonthlyCustomersView.as_view(), name='dashboard-broker-monthly-customers'),
]

