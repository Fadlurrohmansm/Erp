from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_POST
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404,redirect,render
from django.urls import reverse
from django.contrib import messages
from .models import Branch
from .forms import BranchForm

def select_branch(request,branch):
    request.session['branch_id']=branch.pk
    for key in ['csv_import_draft','pos_cost_draft']:request.session.pop(key,None)

@login_required
@require_POST
def branch_switch(request):
    selected=request.POST.get('branch_id','')
    if not selected.isdigit():
        messages.error(request,'Pilih cabang yang valid.');return redirect('dashboard')
    branch=get_object_or_404(Branch,pk=int(selected))
    select_branch(request,branch)
    return redirect('dashboard')

@login_required
def branch_create(request):
    form=BranchForm(request.POST or None)
    if request.method=='POST' and form.is_valid():
        from operations.models import Channel
        with transaction.atomic():
            branch=form.save()
            for name in ['Offline','ShopeeFood','GrabFood','GoFood']:Channel.objects.create(branch=branch,name=name)
        select_branch(request,branch)
        messages.success(request,'Cabang ditambahkan dan dipilih. Lengkapi menu, bahan dan karyawan cabang ini.')
        return redirect('dashboard')
    return render(request,'core/branch_form.html',{'form':form,'creating':True,'back_url':reverse('branch_list')})

@login_required
def branch_list(request):
    from django.db.models import Count, Max, Q, Sum
    from django.utils import timezone
    from core.models import Employee, EmployeeBranchAccess
    from operations.models import Product, Sale

    today = timezone.localdate()
    month_start = today.replace(day=1)
    sales = {
        row['branch']: row for row in Sale._base_manager.filter(status='posted').values('branch').annotate(
            month=Sum('net_revenue', filter=Q(date__gte=month_start, date__lte=today)),
            last=Max('date'),
        )
    }
    staff = dict(Employee._base_manager.filter(status='active').values_list('branch').annotate(n=Count('pk')))
    for branch_id, n in EmployeeBranchAccess.objects.filter(employee__status='active').values_list('branch').annotate(n=Count('pk')):
        staff[branch_id] = staff.get(branch_id, 0) + n
    menus = dict(Product._base_manager.filter(active=True).values_list('branch').annotate(n=Count('pk')))
    branches = list(Branch.objects.order_by('pk'))
    for branch in branches:
        row = sales.get(branch.pk, {})
        branch.month_revenue = row.get('month') or 0
        branch.last_sale = row.get('last')
        branch.staff_count = staff.get(branch.pk, 0)
        branch.menu_count = menus.get(branch.pk, 0)
    month_total = sum(b.month_revenue for b in branches)
    top = max((b.month_revenue for b in branches), default=0)
    for branch in branches:
        branch.bar = round(branch.month_revenue * 100 / top) if top > 0 and branch.month_revenue > 0 else 0
    return render(request, 'core/branches.html', {
        'branch_list': branches,
        'month_start': month_start,
        'today': today,
        'month_total': month_total,
    })


@login_required
def branch_edit(request, branch_id):
    branch = get_object_or_404(Branch, pk=branch_id)
    original_name = branch.name
    form = BranchForm(request.POST if request.method == 'POST' else None, instance=branch)
    if request.method == 'POST' and form.is_valid():
        try:
            with transaction.atomic():
                branch.save(update_fields=['name'])
        except IntegrityError:
            form.add_error('name', 'Nama cabang sudah digunakan.')
        else:
            messages.success(request, f'Nama cabang diperbarui menjadi {branch.name}.')
            return redirect('branch_list')
    return render(request, 'core/branch_form.html', {
        'form': form,
        'branch': branch,
        'original_name': original_name,
        'back_url': reverse('branch_list'),
    })
