import calendar
from collections import Counter
from datetime import datetime

from django.db.models import Q, Sum
from django.db.models.functions import TruncDay, TruncMonth
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.views import APIView

from common.permissions import IsTheOneAdmin
from customers.models import Customer
from payments.models import ManualReceipt, Payment

# Categories shown as dashboard cards, keyed by their frontend category value.
DASHBOARD_CATEGORIES = ['insurance', 'permit', 'fitness', 'puc', 'tax', 'license']


def _month_range(year, month):
    """Aware [start, end) datetime range covering `year`-`month` in the app's
    local timezone. Used instead of `__month` / Trunc* / dates(), which emit
    CONVERT_TZ() and return NULL because the MySQL server has no timezone
    tables loaded. Django converts the aware boundaries to UTC for the query,
    so this is correct regardless of DB timezone support.
    """
    start = timezone.make_aware(datetime(int(year), int(month), 1))
    next_month = (start.month % 12) + 1
    next_year = start.year + (1 if next_month == 1 else 0)
    end = timezone.make_aware(datetime(next_year, next_month, 1))
    return start, end


def _entered_customers(year, month):
    """Customers entered (based on start_date) in the selected period.
    Brokers are excluded — the dashboard tracks customers only."""
    qs = Customer.objects.exclude(is_broker=True)
    if year:
        qs = qs.filter(start_date__year=year)
    if month:
        qs = qs.filter(start_date__month=month)
    return qs


def _entered_receipts(year, month):
    """Manual receipts entered in the selected period based on date."""
    qs = ManualReceipt.objects.all()
    if year:
        qs = qs.filter(date__year=year)
    if month:
        qs = qs.filter(date__month=month)
    return qs


def _available_years():
    """Years that have entered customers (based on start_date) + manual receipts (based on date)."""
    years = set()
    for sd in Customer.objects.exclude(is_broker=True).exclude(start_date__isnull=True).values_list('start_date', flat=True):
        years.add(sd.year)
    for d in ManualReceipt.objects.exclude(date__isnull=True).values_list('date', flat=True):
        years.add(d.year)
    return sorted(years, reverse=True)


def _category_summary(value, base=None):
    """Count + amounts for a category within `base` (default: all customers),
    using the exact same matching rule as customers/filters.py (primary
    `category` field OR the `categories` JSON list) so dashboard numbers
    always match the category pages.

    Note: a customer may belong to several categories (via the `categories`
    JSON list), so a customer's full amounts count towards every category
    they belong to. This mirrors what each category page shows.
    """
    if base is None:
        base = Customer.objects.exclude(is_broker=True)
    qs = base.filter(Q(category=value) | Q(categories__icontains=f'"{value}"')).distinct()
    totals = qs.aggregate(total=Sum('amount_total'), paid=Sum('amount_paid'))
    total = float(totals['total'] or 0)
    paid = float(totals['paid'] or 0)
    return {
        'count': qs.count(),
        'total': f'{total:.2f}',
        'paid': f'{paid:.2f}',
        'pending': f'{max(total - paid, 0):.2f}',
    }


def _manual_receipt_summary(base=None):
    """Count + amounts for manual receipts (one-off customers entered through
    the Generate Manual Receipt flow, which have no category)."""
    if base is None:
        base = ManualReceipt.objects.all()
    qs = base
    totals = qs.aggregate(
        total=Sum('amount_total'), paid=Sum('amount_paid'), pending=Sum('amount_pending'),
    )
    total = float(totals['total'] or 0)
    paid = float(totals['paid'] or 0)
    pending = float(totals['pending'] or 0)
    return {
        'count': qs.count(),
        'total': f'{total:.2f}',
        'paid': f'{paid:.2f}',
        'pending': f'{pending:.2f}',
    }


class DashboardSummaryView(APIView):
    permission_classes = [IsTheOneAdmin]

    def get(self, request):
        # The category cards and the collection KPIs are always all-time so they
        # mirror the standalone Category pages (which have no date filter). The
        # year/month filter scopes the two trend charts only. Brokers are
        # excluded everywhere.
        all_customers = Customer.objects.exclude(is_broker=True)
        all_receipts = ManualReceipt.objects.all()

        # Per-category cards: same counting/matching rule as customers/filters.py
        # (primary `category` OR the `categories` JSON list), so every card's
        # count and amounts line up exactly with its Category page.
        category_totals = {cat: _category_summary(cat, all_customers) for cat in DASHBOARD_CATEGORIES}
        category_totals['manual'] = _manual_receipt_summary(all_receipts)

        category_counts = {cat: info['count'] for cat, info in category_totals.items()}

        # Total Customers = unique non-broker customers + manual receipts. It must
        # NOT be the sum of the category cards, which double-counts any customer
        # that belongs to multiple categories.
        total_customers = all_customers.count() + all_receipts.count()

        # Collection KPIs are the sum of the (all-time) category cards, so they
        # always equal the amounts shown on the Category pages.
        total_collection = sum(float(info['paid']) for info in category_totals.values())
        pending_collection = sum(float(info['pending']) for info in category_totals.values())

        years = _available_years()

        return Response({
            'success': True,
            'data': {
                'total_customers': total_customers,
                'totalCustomers': total_customers,
                'total_collection': f'{total_collection:.2f}',
                'totalCollection': f'{total_collection:.2f}',
                'pending_collection': f'{pending_collection:.2f}',
                'pendingCollection': f'{pending_collection:.2f}',
                'years': years,
                'category_counts': category_counts,
                'categoryCounts': category_counts,
                'category_totals': category_totals,
                'categoryTotals': category_totals,
            },
        })


class MonthlyCollectionView(APIView):
    permission_classes = [IsTheOneAdmin]

    def get(self, request):
        year = request.query_params.get('year')
        month = request.query_params.get('month')

        # Payments from customers entered in the period
        qs = Payment.objects.filter(customer_id__in=_entered_customers(year, month))
        manual_qs = _entered_receipts(year, month)

        if month:
            y = int(year or timezone.localdate().year)
            m = int(month)
            rows = (
                qs.exclude(customer__start_date__isnull=True)
                .annotate(day=TruncDay('customer__start_date'))
                .values('day')
                .annotate(total=Sum('amount'))
            )
            by_day = {row['day'].day: float(row['total'] or 0) for row in rows if row['day'] is not None}
            
            manual_rows = (
                manual_qs.exclude(date__isnull=True)
                .annotate(day=TruncDay('date'))
                .values('day')
                .annotate(total=Sum('amount_paid'))
            )
            for row in manual_rows:
                if row['day'] is not None:
                    by_day[row['day'].day] = by_day.get(row['day'].day, 0) + float(row['total'] or 0)
                    
            data = [
                {'month': datetime(y, m, d).strftime('%d %b'), 'total': by_day.get(d, 0)}
                for d in range(1, calendar.monthrange(y, m)[1] + 1)
            ]
        else:
            rows = (
                qs.exclude(customer__start_date__isnull=True)
                .annotate(month=TruncMonth('customer__start_date'))
                .values('month')
                .annotate(total=Sum('amount'))
            )
            by_key = {
                (row['month'].year, row['month'].month): float(row['total'] or 0)
                for row in rows if row['month'] is not None
            }
            
            manual_rows = (
                manual_qs.exclude(date__isnull=True)
                .annotate(month=TruncMonth('date'))
                .values('month')
                .annotate(total=Sum('amount_paid'))
            )
            for row in manual_rows:
                if row['month'] is not None:
                    key = (row['month'].year, row['month'].month)
                    by_key[key] = by_key.get(key, 0) + float(row['total'] or 0)
                    
            years = sorted({y for y, _ in by_key})
            if year:
                years = [int(year)]
            if not years:
                years = [timezone.localdate().year]
            data = [
                {'month': datetime(y, m, 1).strftime('%b %Y'), 'total': by_key.get((y, m), 0)}
                for y in range(years[0], years[-1] + 1)
                for m in range(1, 13)
            ]
        return Response({'success': True, 'data': data})


class MonthlyCustomersView(APIView):
    permission_classes = [IsTheOneAdmin]

    def get(self, request):
        year = request.query_params.get('year')
        month = request.query_params.get('month')

        qs = _entered_customers(year, month)
        manual_qs = _entered_receipts(year, month)

        monthly = Counter()
        daily = Counter()
        for start_date in qs.values_list('start_date', flat=True):
            if not start_date:
                continue
            monthly[(start_date.year, start_date.month)] += 1
            daily[(start_date.year, start_date.month, start_date.day)] += 1
            
        for date in manual_qs.values_list('date', flat=True):
            if not date:
                continue
            monthly[(date.year, date.month)] += 1
            daily[(date.year, date.month, date.day)] += 1

        if month:
            y = int(year or timezone.localdate().year)
            m = int(month)
            data = [
                {'month': datetime(y, m, d).strftime('%d %b'), 'count': daily.get((y, m, d), 0)}
                for d in range(1, calendar.monthrange(y, m)[1] + 1)
            ]
        else:
            years = sorted({y for y, _ in monthly})
            if year:
                years = [int(year)]
            if not years:
                years = [timezone.localdate().year]
            data = [
                {'month': datetime(y, m, 1).strftime('%b %Y'), 'count': monthly.get((y, m), 0)}
                for y in range(years[0], years[-1] + 1)
                for m in range(1, 13)
            ]
        return Response({'success': True, 'data': data})


# ---------------------------------------------------------------------------
# Broker-scoped dashboard views
# These mirror the main dashboard views but are scoped to is_broker=True
# customers. Manual receipts are not included because broker records are
# entered through the customer form with is_broker=True, not via ManualReceipt.
# ---------------------------------------------------------------------------

def _broker_customers(year=None, month=None):
    """Broker customers (is_broker=True) entered in the selected period."""
    qs = Customer.objects.filter(is_broker=True)
    if year:
        qs = qs.filter(start_date__year=year)
    if month:
        qs = qs.filter(start_date__month=month)
    return qs


def _broker_available_years():
    """Years that have broker customers based on start_date."""
    years = set()
    for sd in Customer.objects.filter(is_broker=True).exclude(start_date__isnull=True).values_list('start_date', flat=True):
        years.add(sd.year)
    return sorted(years, reverse=True)


def _broker_category_summary(value):
    """Count + amounts for a given service category among broker customers."""
    base = Customer.objects.filter(is_broker=True)
    qs = base.filter(Q(category=value) | Q(categories__icontains=f'"{value}"')).distinct()
    totals = qs.aggregate(total=Sum('amount_total'), paid=Sum('amount_paid'))
    total = float(totals['total'] or 0)
    paid = float(totals['paid'] or 0)
    return {
        'count': qs.count(),
        'total': f'{total:.2f}',
        'paid': f'{paid:.2f}',
        'pending': f'{max(total - paid, 0):.2f}',
    }


class BrokerDashboardSummaryView(APIView):
    permission_classes = [IsTheOneAdmin]

    def get(self, request):
        all_brokers = Customer.objects.filter(is_broker=True)

        # Broker service breakdown — matches BROKER_SERVICES in the broker form
        # (Transfer, HPT, HPA, Insurance, Permit, Fitness, Tax, Odit, Other).
        BROKER_CATEGORIES = ['transfer', 'hpt', 'hpa', 'insurance', 'permit', 'fitness', 'tax', 'odit', 'other']
        category_totals = {cat: _broker_category_summary(cat) for cat in BROKER_CATEGORIES}
        category_counts = {cat: info['count'] for cat, info in category_totals.items()}

        total_brokers = all_brokers.count()
        total_collection = sum(float(info['paid']) for info in category_totals.values())
        pending_collection = sum(float(info['pending']) for info in category_totals.values())

        years = _broker_available_years()

        return Response({
            'success': True,
            'data': {
                'totalCustomers': total_brokers,
                'totalCollection': f'{total_collection:.2f}',
                'pendingCollection': f'{pending_collection:.2f}',
                'years': years,
                'categoryCounts': category_counts,
                'categoryTotals': category_totals,
            },
        })


class BrokerMonthlyCollectionView(APIView):
    permission_classes = [IsTheOneAdmin]

    def get(self, request):
        year = request.query_params.get('year')
        month = request.query_params.get('month')

        # Payments from broker customers entered in the period
        qs = Payment.objects.filter(customer_id__in=_broker_customers(year, month))

        if month:
            y = int(year or timezone.localdate().year)
            m = int(month)
            rows = (
                qs.exclude(customer__start_date__isnull=True)
                .annotate(day=TruncDay('customer__start_date'))
                .values('day')
                .annotate(total=Sum('amount'))
            )
            by_day = {row['day'].day: float(row['total'] or 0) for row in rows if row['day'] is not None}
            data = [
                {'month': datetime(y, m, d).strftime('%d %b'), 'total': by_day.get(d, 0)}
                for d in range(1, calendar.monthrange(y, m)[1] + 1)
            ]
        else:
            rows = (
                qs.exclude(customer__start_date__isnull=True)
                .annotate(month=TruncMonth('customer__start_date'))
                .values('month')
                .annotate(total=Sum('amount'))
            )
            by_key = {
                (row['month'].year, row['month'].month): float(row['total'] or 0)
                for row in rows if row['month'] is not None
            }
            years = sorted({y for y, _ in by_key})
            if year:
                years = [int(year)]
            if not years:
                years = [timezone.localdate().year]
            data = [
                {'month': datetime(y, m, 1).strftime('%b %Y'), 'total': by_key.get((y, m), 0)}
                for y in range(years[0], years[-1] + 1)
                for m in range(1, 13)
            ]
        return Response({'success': True, 'data': data})


class BrokerMonthlyCustomersView(APIView):
    permission_classes = [IsTheOneAdmin]

    def get(self, request):
        year = request.query_params.get('year')
        month = request.query_params.get('month')

        qs = _broker_customers(year, month)

        monthly = Counter()
        daily = Counter()
        for start_date in qs.values_list('start_date', flat=True):
            if not start_date:
                continue
            monthly[(start_date.year, start_date.month)] += 1
            daily[(start_date.year, start_date.month, start_date.day)] += 1

        if month:
            y = int(year or timezone.localdate().year)
            m = int(month)
            data = [
                {'month': datetime(y, m, d).strftime('%d %b'), 'count': daily.get((y, m, d), 0)}
                for d in range(1, calendar.monthrange(y, m)[1] + 1)
            ]
        else:
            years = sorted({y for y, _ in monthly})
            if year:
                years = [int(year)]
            if not years:
                years = [timezone.localdate().year]
            data = [
                {'month': datetime(y, m, 1).strftime('%b %Y'), 'count': monthly.get((y, m), 0)}
                for y in range(years[0], years[-1] + 1)
                for m in range(1, 13)
            ]
        return Response({'success': True, 'data': data})
