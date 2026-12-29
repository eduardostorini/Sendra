(() => {
    const form = document.querySelector('.cal-form');
    const rows = [...form.querySelectorAll('.cal-row')];
    const dialog = document.querySelector('#cal-dialog');
    const targets = [...dialog.querySelectorAll('input')];
    const apply = dialog.querySelector('#cal-apply');
    const picker = document.querySelector('#cal-picker');
    const savedIndex = picker?.selectedIndex;
    const status = form.querySelector('#cal-status');
    const name = form.elements.namedItem('name');
    const toggle = row => row.querySelector('[type=checkbox]');
    const ranges = row => [...row.querySelectorAll('.cal-range')];
    const values = row => ranges(row).map(el => [...el.querySelectorAll('input')].map(input => input.value));
    const snapshot = () => JSON.stringify([name.value, ...rows.map(row => toggle(row).checked ? values(row) : null)]);
    const initial = snapshot();
    const serverError = form.querySelector('.cal-alert');
    const duration = min => [Math.floor(min/60) ? Math.floor(min/60)+'h' : '', min%60 ? min%60+'m' : ''].filter(Boolean).join(' ');
    const minutes = stamp => Number(stamp.slice(0,2))*60 + Number(stamp.slice(3));
    const dirty = () => initial !== snapshot();
    let source;
    let submitting = false;

    function render() {
        let total = 0, active = 0, invalid = false;
        for (const row of rows) {
            const on = toggle(row).checked;
            const slots = ranges(row);
            row.querySelector('.cal-off').hidden = on;
            row.querySelector('.cal-actions').hidden = !on;
            row.querySelector('.cal-add').hidden = slots.length >= 12;
            const error = row.querySelector('.cal-error');
            let problem = '', sum = 0;
            const times = [];
            for (const slot of slots) {
                slot.hidden = !on;
                slot.querySelector('.cal-remove').hidden = slots.length === 1;
                const fields = [...slot.querySelectorAll('input')];
                fields.forEach(input => { input.disabled = !on; input.removeAttribute('aria-invalid'); });
                if (!on) continue;
                const [a,b] = fields.map(input => input.value);
                if (!a || !b) problem = 'Enter a start and end time.';
                else if (a >= b) problem = 'End time must be later than start time.';
                else times.push([minutes(a),minutes(b)]);
            }
            const track = row.querySelector('.cal-track');
            track.replaceChildren();
            let last = 0;
            for (const [start,end] of times.sort((a,b)=>a[0]-b[0])) {
                if (start < last) problem = 'Time ranges overlap. Adjust the start or end time.';
                last = end;
                sum += end - start;
                const bar = document.createElement('span');
                bar.style.left = start/14.4+'%';
                bar.style.width = (end-start)/14.4+'%';
                track.append(bar);
            }
            error.hidden = !problem;
            error.textContent = problem;
            row.querySelector('.cal-copy').disabled = !!problem;
            row.querySelector('.cal-visual').hidden = !on;
            row.querySelector('.cal-visual small').textContent = problem ? '—' : duration(sum);
            if (problem) {
                invalid = true;
                row.querySelectorAll('[type=time]').forEach(input => input.setAttribute('aria-invalid','true'));
            }
            if (on) active++;
            total += sum;
        }
        for (const button of form.querySelectorAll('[data-preset]')) {
            button.setAttribute('aria-pressed',rows.every((row,i)=>toggle(row).checked === (i < Number(button.dataset.preset))));
        }
        form.querySelector('#cal-summary').textContent = active+' active day'+(active===1?'':'s')+(invalid || !active ? '' : ' · '+duration(total)+' per week');
        const problem = invalid ? 'Check the highlighted hours.' : !active ? 'Enable at least one day.' : '';
        status.textContent = problem || (serverError ? 'Not saved' : '') || (dirty() ? 'Unsaved changes' : (form.querySelector('[name=id]') ? 'Saved' : 'New calendar'));
        status.classList.toggle('invalid',!!problem);
        form.querySelector('[type=submit]').disabled = !!problem;
        form.querySelector('[type=reset]').disabled = !dirty();
    }

    function replaceHours(row, hours) {
        const template = row.querySelector('.cal-range');
        const off = row.querySelector('.cal-off');
        ranges(row).forEach(range=>range.remove());
        for (const pair of hours) {
            const slot = template.cloneNode(true);
            slot.querySelectorAll('input').forEach((input,i)=>{input.value=pair[i];});
            off.before(slot);
        }
    }

    function choose(n) {
        targets.forEach((input,i)=>{input.checked = !input.disabled && i<n;});
        apply.disabled = !targets.some(input=>input.checked);
    }
    rows.forEach(row=>{
        row.querySelector('.cal-copy').onclick = ()=>{
            source = row;
            dialog.querySelector('#cal-copy-title').textContent = 'Copy '+row.dataset.day+' hours';
            dialog.querySelector('#cal-source').textContent = values(row).map(pair=>pair.join(' – ')).join('  ·  ');
            targets.forEach((input,i)=>{input.disabled = rows[i]===row; input.parentElement.hidden=input.disabled;});
            choose(0);
            dialog.showModal();
        };
        row.querySelector('.cal-add').onclick = ()=>{
            const hours = values(row);
            hours.push(['','']);
            replaceHours(row,hours);
            render();
            ranges(row).at(-1).querySelector('input').focus();
        };
        row.addEventListener('click',event=>{
            const button = event.target.closest('.cal-remove');
            if (!button) return;
            button.closest('.cal-range').remove();
            render();
            row.querySelector('.cal-add').focus();
        });
    });
    dialog.querySelector('#cal-cancel').onclick = ()=>dialog.close();
    dialog.querySelectorAll('[data-copy]').forEach(button=>button.onclick=()=>choose(Number(button.dataset.copy)));
    dialog.onchange = ()=>{apply.disabled = !targets.some(input=>input.checked);};
    apply.onclick = ()=>{
        for (const input of targets.filter(input=>input.checked)) {
            const row=rows[Number(input.value)];
            toggle(row).checked=true;
            replaceHours(row,values(source));
        }
        dialog.close();
        render();
    };
    form.querySelectorAll('[data-preset]').forEach(button=>button.onclick=()=>{
        rows.forEach((row,i)=>{ toggle(row).checked=i<Number(button.dataset.preset); });
        render();
    });
    form.oninput = () => { if (serverError) serverError.hidden=true; render(); };
    form.onchange = render;
    form.onreset = event=>{
        event.preventDefault();
        const [original,...days] = JSON.parse(initial);
        name.value = original;
        rows.forEach((row,i)=>{
            toggle(row).checked = !!days[i];
            replaceHours(row,days[i] || [['09:00','18:00']]);
        });
        render();
    };
    form.onsubmit = event=>{
        if (!name.value.trim()) {
            event.preventDefault();
            name.value='';
            name.reportValidity();
            return;
        }
        submitting=true;
        form.querySelector('[type=submit]').disabled=true;
        status.textContent='Saving…';
    };
    if (picker) picker.onchange = ()=>{
        if (dirty() && !confirm('Discard unsaved changes and switch calendars?')) {
            picker.selectedIndex=savedIndex;
            return;
        }
        submitting=true;
        location.assign(picker.value);
    };
    window.addEventListener('beforeunload',event=>{
        if (!submitting && dirty()) {event.preventDefault(); event.returnValue='';}
    });
    window.addEventListener('pageshow',()=>{submitting=false;render();});
    render();
})();
