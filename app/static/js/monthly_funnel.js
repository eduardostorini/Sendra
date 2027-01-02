(() => {
  const panel = document.querySelector('#monthly-funnel');
  const series = JSON.parse(panel.dataset.series);
  const length = Number(panel.dataset.length);
  const buttons = [...panel.querySelectorAll('button')];
  const paths = panel.querySelectorAll('.mf-plot path');
  const format = n => n.toLocaleString('en-US');
  const compact = new Intl.NumberFormat('en', {notation:'compact', maximumFractionDigits:1});
  function show(index) {
    buttons.forEach((button,i) => button.setAttribute('aria-pressed', i === index));
    const {label, link} = buttons[index].dataset;
    const {current, prior, total} = series[index];
    panel.querySelector('#mf-title').textContent = label + ' · ' + format(total);
    const more = panel.querySelector('#mf-link');
    more.href = link;
    more.textContent = 'View ' + label.toLowerCase() + ' report →';
    const peak = Math.max(4, Math.ceil(Math.max(...current,...prior)/4)*4);
    const x = i => 1000*i/(length-1);
    const line = values => values.map((v,i) => (i ? 'L' : 'M') + x(i) + ',' + (218-216*v/peak)).join(' ');
    paths[0].setAttribute('d',line(current)+' L'+x(current.length-1)+',220 L0,220 Z');
    paths[1].setAttribute('d',line(prior));
    paths[2].setAttribute('d',line(current));
    panel.querySelector('.mf-scale').replaceChildren(...[4,3,2,1,0].map(n => {
      const tick = document.createElement('span');
      tick.textContent = compact.format(peak*n/4);
      return tick;
    }));
    const days = panel.querySelector('.mf-days');
    days.replaceChildren();
    for (let i=0; i<length; i++) {
      const tick = document.createElement('div');
      tick.style.left = x(i)/10+'%';
      tick.dataset.day = String(i+1).padStart(2,'0');
      if (i<current.length) {
        tick.tabIndex = 0;
        tick.dataset.tip = 'Day '+(i+1)+' · '+format(current[i])+' / '+(prior[i] == null ? '—' : format(prior[i]));
        tick.setAttribute('aria-label', tick.dataset.tip);
      }
      if (i===current.length-1) {
        tick.className = 'mf-last';
        tick.style.setProperty('--point', (218-216*current[i]/peak)/2.2+'%');
      }
      days.append(tick);
    }
  }
  buttons.forEach((button,i) => button.addEventListener('click',()=>show(i)));
  show(1);
})();

