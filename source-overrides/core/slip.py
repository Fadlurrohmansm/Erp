"""Slip gaji: one set of rows for the web preview, the A4 PDF and the phone PNG.

The rows follow SlipLayout. Hidden rows never change the net salary; a subtotal is printed only when
the rows on the slip add up to it, so a slip with hidden rows never shows a sum that does not match.
"""
from decimal import Decimal
from io import BytesIO
from xml.sax.saxutils import escape


def rupiah(value):
    from operations.templatetags.erp import rupiah as format_rupiah
    return format_rupiah(value)


def _row(label, note, amount):
    return {'label': label, 'note': note, 'amount': Decimal(amount)}


def slip_parts(payroll, layout, kasbon_left=None):
    rate = layout.show_rate_details
    earnings, deductions = [], []
    if layout.show_base_salary:
        if payroll.pay_scheme == 'daily':
            days = payroll.present_days + payroll.late_days
            earnings.append(_row('Gaji harian', f'{days} hari × {rupiah(payroll.daily_rate)}' if rate else '', payroll.payable_base_salary))
        else:
            earnings.append(_row('Gaji pokok periode', '', payroll.payable_base_salary))
    if layout.show_fuel and payroll.fuel_allowance:
        earnings.append(_row('Uang bensin', '', payroll.fuel_allowance))
    if layout.show_punctual_bonus and payroll.punctual_bonus:
        note = f'{payroll.punctual_days} hari × {rupiah(payroll.punctual_bonus_per_day)}' if rate else ''
        earnings.append(_row('Bonus tepat waktu', note, payroll.punctual_bonus))
    if layout.show_extras:
        for extra in payroll.extras.all():
            earnings.append(_row(extra.description, 'Bonus atau tunjangan', extra.amount))
    if payroll.kasbon_deduction:
        note = f'Sisa kasbon {rupiah(kasbon_left)}' if kasbon_left is not None else ''
        deductions.append(_row('Potong kasbon', note, payroll.kasbon_deduction))
    if layout.show_deduction:
        if payroll.manual_deduction:
            deductions.append(_row(payroll.deduction_label, '', payroll.manual_deduction))
        for group in payroll.deduction_groups:
            deductions.append(_row(f"Potongan {group['label'].lower()}", f"{group['days']} hari" if rate else '', group['amount']))

    gross = Decimal(payroll.payable_base_salary + payroll.fuel_allowance + payroll.punctual_bonus + payroll.manual_bonus)
    taken = Decimal(payroll.kasbon_deduction + payroll.manual_deduction + payroll.automatic_deduction)
    earned_total = gross if len(earnings) > 1 and sum(r['amount'] for r in earnings) == gross else None
    deducted_total = taken if len(deductions) > 1 and sum(r['amount'] for r in deductions) == taken else None

    identity = [('Nama', payroll.employee.full_name)]
    if layout.show_employee_code:
        identity.append(('Kode karyawan', payroll.employee.employee_code))
    if layout.show_position:
        scheme = 'gaji harian' if payroll.pay_scheme == 'daily' else 'gaji bulanan'
        identity.append(('Jabatan', f'{payroll.role_name or payroll.employee.position} · {scheme}'))
    identity.append(('Periode', payroll.period_label))
    if layout.show_work_branches:
        rows = payroll.branch_work_rows
        if rows:
            text = rows[0]['name'] if len(rows) == 1 else '; '.join(f"{r['name']}: {r['days']} hari" for r in rows)
            identity.append(('Cabang kerja', text))

    attendance = []
    if layout.show_attendance:
        attendance = [('Hadir', payroll.present_days), ('Terlambat', payroll.late_days), ('Tidak hadir', payroll.absent_days),
                      ('Izin', payroll.leave_days), ('Sakit', payroll.sick_days)]
        if payroll.start_date:
            attendance.append(('Libur dalam periode', payroll.off_days))
        else:
            label = 'Libur, izin, sakit / jatah' if payroll.deduction_policy.get('quota_mode') == 'shared' else 'Libur / jatah'
            attendance += [(label, f'{payroll.quota_used_days} / {payroll.monthly_leave_quota}'), ('Melebihi jatah', payroll.excess_off_days)]
        attendance.append(('Tepat waktu', payroll.punctual_days))

    payment = payroll.active_payment
    return {
        'identity': identity, 'earnings': earnings, 'deductions': deductions,
        'earned_total': earned_total, 'deducted_total': deducted_total, 'net': payroll.net_salary,
        'attendance': attendance, 'paid_date': payment.paid_date if payment else None,
        'notes': payroll.notes if layout.show_notes else '', 'footer': layout.footer if layout.show_footer else '',
    }


# PDF -------------------------------------------------------------------------------------------

INK, MUTED, LINE, FILL = '#141414', '#6b6b67', '#e6e5e1', '#f5f5f3'
GREEN, GREEN_DARK, TINT, RED = '#1f8a4c', '#0f5c31', '#eef6f1', '#b42f2f'


def build_slip_pdf(payroll, layout, business_name, phone=False):
    """A4 for printing; phone=True gives one narrow page sized to its content, for the PNG sent by chat."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.enums import TA_RIGHT
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
    from .models import kasbon_balance

    parts = slip_parts(payroll, layout, kasbon_balance(payroll.employee) if payroll.kasbon_deduction else None)
    c = colors.HexColor

    def style(name, size, color=INK, bold=False, leading=None, align=0):
        return ParagraphStyle(name, fontName='Helvetica-Bold' if bold else 'Helvetica', fontSize=size,
                              leading=leading or size * 1.3, textColor=c(color), alignment=align)

    s_business = style('business', 9, MUTED)
    s_title = style('title', 16, INK, True, 20)
    s_period = style('period', 10, MUTED)
    s_label = style('label', 8, MUTED)
    s_value = style('value', 10, INK)
    s_section = style('section', 9, MUTED, True)
    s_line = style('line', 10, INK, leading=13)
    s_amount = style('amount', 10, INK, leading=13, align=TA_RIGHT)
    s_minus = style('minus', 10, RED, leading=13, align=TA_RIGHT)
    s_strong = style('strong', 10, INK, True, 13)
    s_strong_amount = style('strongamount', 10, INK, True, 13, TA_RIGHT)
    s_net_label = style('netlabel', 9, '#d9efe1')
    s_net = style('net', 24 if not phone else 22, '#ffffff', True, 28)
    s_net_meta = style('netmeta', 8.5, '#d9efe1')
    s_total = style('total', 12, GREEN_DARK, True, 15)
    s_total_amount = style('totalamount', 12, GREEN_DARK, True, 15, TA_RIGHT)
    s_att_value = style('attvalue', 14, INK, True, 17)
    s_att_label = style('attlabel', 8, MUTED, leading=10)
    s_note = style('note', 9, INK, leading=13)
    s_footer = style('footer', 8.5, MUTED, leading=12)

    page_w = 300 if phone else A4[0]
    margin = 16 if phone else 51
    width = page_w - 2 * margin - 12  # SimpleDocTemplate keeps 6pt padding on each side of the frame

    def p(text, st):
        return Paragraph(escape(str(text)), st)

    def money_lines(rows, minus=False):
        data = []
        for r in rows:
            label = escape(r['label']) + (f'<br/><font size="8" color="{MUTED}">{escape(r["note"])}</font>' if r['note'] else '')
            amount = ('- ' if minus else '') + rupiah(r['amount'])
            data.append([Paragraph(label, s_line), Paragraph(escape(amount), s_minus if minus else s_amount)])
        return data

    def lines_table(data, total=None, minus=False):
        if total is not None:
            data = data + [[p('Total ' + ('potongan' if minus else 'penghasilan'), s_strong),
                            p(('- ' if minus else '') + rupiah(total), s_strong_amount)]]
        t = Table(data, colWidths=[width * .64, width * .36])
        cmds = [('VALIGN', (0, 0), (-1, -1), 'TOP'), ('LEFTPADDING', (0, 0), (-1, -1), 0), ('RIGHTPADDING', (0, 0), (-1, -1), 0),
                ('TOPPADDING', (0, 0), (-1, -1), 6), ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
                ('LINEBELOW', (0, 0), (-1, -2), 0.5, c(LINE))]
        if total is not None:
            cmds.append(('LINEABOVE', (0, -1), (-1, -1), 0.8, c(INK)))
        t.setStyle(TableStyle(cmds))
        return t

    # head: business, slip title, period; the net salary is the one coloured block
    head_text = [p(business_name, s_business), Spacer(1, 2), p(layout.title, s_title), Spacer(1, 2), p(payroll.period_label, s_period)]
    net_cells = [[p('Gaji bersih', s_net_label)], [p(rupiah(parts['net']), s_net)]]
    if parts['paid_date']:
        net_cells.append([p(f"Dibayar {parts['paid_date']:%d/%m/%Y}", s_net_meta)])
    net_w = width if phone else 190
    net = Table(net_cells, colWidths=[net_w], cornerRadii=[8, 8, 8, 8])
    net.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), c(GREEN)), ('LEFTPADDING', (0, 0), (-1, -1), 14),
                             ('RIGHTPADDING', (0, 0), (-1, -1), 14), ('TOPPADDING', (0, 0), (-1, -1), 1),
                             ('BOTTOMPADDING', (0, 0), (-1, -1), 1), ('TOPPADDING', (0, 0), (-1, 0), 12),
                             ('BOTTOMPADDING', (0, -1), (-1, -1), 12)]))
    story = []
    if phone:
        story += head_text + [Spacer(1, 12), net]
    else:
        head = Table([[head_text, net]], colWidths=[width - net_w, net_w])
        head.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'MIDDLE'), ('LEFTPADDING', (0, 0), (-1, -1), 0),
                                  ('RIGHTPADDING', (0, 0), (-1, -1), 0), ('TOPPADDING', (0, 0), (-1, -1), 0), ('BOTTOMPADDING', (0, 0), (-1, -1), 0)]))
        story.append(head)

    # who and when, two columns of label over value
    cells = [[p(label, s_label), p(value, s_value)] for label, value in parts['identity']]
    if len(cells) % 2:
        cells.append('')
    ident = Table([cells[i:i + 2] for i in range(0, len(cells), 2)], colWidths=[width / 2] * 2)
    ident.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP'), ('LEFTPADDING', (0, 0), (-1, -1), 0), ('RIGHTPADDING', (0, 0), (-1, -1), 8),
                               ('TOPPADDING', (0, 0), (-1, -1), 5), ('BOTTOMPADDING', (0, 0), (-1, -1), 5)]))
    story += [Spacer(1, 16), ident]

    if parts['earnings']:
        story += [Spacer(1, 14), p('Penghasilan', s_section), Spacer(1, 2),
                  lines_table(money_lines(parts['earnings']), parts['earned_total'])]
    if parts['deductions']:
        story += [Spacer(1, 12), p('Potongan', s_section), Spacer(1, 2),
                  lines_table(money_lines(parts['deductions'], minus=True), parts['deducted_total'], minus=True)]
    total = Table([[p('Gaji bersih', s_total), p(rupiah(parts['net']), s_total_amount)]], colWidths=[width * .5, width * .5], cornerRadii=[6, 6, 6, 6])
    total.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), c(TINT)), ('LEFTPADDING', (0, 0), (-1, -1), 12), ('RIGHTPADDING', (0, 0), (-1, -1), 12),
                               ('TOPPADDING', (0, 0), (-1, -1), 10), ('BOTTOMPADDING', (0, 0), (-1, -1), 10), ('VALIGN', (0, 0), (-1, -1), 'MIDDLE')]))
    story += [Spacer(1, 12), total]

    if parts['attendance']:
        per_row = 3 if phone else 4
        cells = [[p(value, s_att_value), p(label, s_att_label)] for label, value in parts['attendance']]
        empty = (-len(cells)) % per_row
        cells += [''] * empty
        grid = Table([cells[i:i + per_row] for i in range(0, len(cells), per_row)], colWidths=[width / per_row] * per_row)
        cmds = [('BACKGROUND', (0, 0), (-1, -1), c(FILL)), ('INNERGRID', (0, 0), (-1, -1), 4, colors.white),
                ('VALIGN', (0, 0), (-1, -1), 'TOP'), ('LEFTPADDING', (0, 0), (-1, -1), 10), ('RIGHTPADDING', (0, 0), (-1, -1), 6),
                ('TOPPADDING', (0, 0), (-1, -1), 8), ('BOTTOMPADDING', (0, 0), (-1, -1), 8)]
        rows = len(cells) // per_row
        for i in range(empty):
            cmds.append(('BACKGROUND', (per_row - 1 - i, rows - 1), (per_row - 1 - i, rows - 1), colors.white))
        grid.setStyle(TableStyle(cmds))
        story += [Spacer(1, 16), p('Rekap absensi', s_section), Spacer(1, 6), grid]

    if parts['notes']:
        note = Table([[Paragraph(f'<b>Catatan</b><br/>{escape(parts["notes"])}', s_note)]], colWidths=[width], cornerRadii=[6, 6, 6, 6])
        note.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), c(FILL)), ('LEFTPADDING', (0, 0), (-1, -1), 12),
                                  ('RIGHTPADDING', (0, 0), (-1, -1), 12), ('TOPPADDING', (0, 0), (-1, -1), 9), ('BOTTOMPADDING', (0, 0), (-1, -1), 9)]))
        story += [Spacer(1, 12), note]
    if parts['footer']:
        story += [Spacer(1, 10), p(parts['footer'], s_footer)]

    top, bottom = (24, 30) if phone else (46, 48)
    page_h = A4[1]
    if phone:
        used = 0
        for flowable in story:
            used += flowable.wrap(width, 10 ** 6)[1] + flowable.getSpaceBefore() + flowable.getSpaceAfter()
        page_h = used + top + bottom + 12 + 8

    def chrome(canvas, document):
        canvas.saveState()
        canvas.setFillColor(c(GREEN))
        left, right = margin + 6, page_w - margin - 6  # the content edges inside the frame padding
        canvas.rect(left, page_h - top + 10, right - left, 3, fill=1, stroke=0)
        canvas.setFont('Helvetica', 7.5)
        canvas.setFillColor(c(MUTED))
        canvas.drawString(left, 14, f'Slip gaji · {business_name}')
        if not phone:
            canvas.setStrokeColor(c(LINE))
            canvas.line(left, 28, right, 28)
            canvas.drawRightString(right, 14, f'Halaman {document.page}')
        canvas.restoreState()

    buffer = BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=(page_w, page_h), leftMargin=margin, rightMargin=margin, topMargin=top, bottomMargin=bottom,
                            title=f'Slip gaji {payroll.employee.full_name} {payroll.period_label}', author=business_name)
    doc.build(story, onFirstPage=chrome, onLaterPages=chrome)
    return buffer.getvalue()
