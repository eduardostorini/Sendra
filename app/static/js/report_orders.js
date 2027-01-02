document.querySelector('#orders').addEventListener('change', async event => {
  const file = event.target.files[0];
  const table = document.querySelector('#order-table');
  const status = document.querySelector('#order-status');
  const summary = document.querySelector('#store-summary');
  summary.replaceChildren();
  table.hidden = true;
  table.tBodies[0].replaceChildren();
  if (!file) return;
  try {
    const lines = (await file.text()).trim().split(/\r?\n/);
    if (lines.shift() !== 'date,currency,total' || !lines.length) throw Error('Check the header and include at least one order.');
    const groups = new Map();
    lines.forEach((line, index) => {
      const [date, currency, total] = line.split(',');
      if (!/^\d{4}-\d{2}-\d{2},[A-Z]{3},\d{1,10}(\.\d{1,2})?$/.test(line) ||
          !Number.isFinite(Date.parse(date)) || new Date(date).toISOString().slice(0,10) !== date)
        throw Error('Invalid order on line ' + (index + 2));
      const month = date.slice(0,7);
      const key = month + currency;
      const group = groups.get(key) || {month, currency, count:0, cents:0};
      group.count++;
      group.cents += Math.round(Number(total) * 100);
      groups.set(key, group);
    });
    for (const key of [...groups.keys()].sort().reverse()) {
      const {month, currency, count, cents} = groups.get(key);
      const row = table.tBodies[0].insertRow();
      for (const cell of [month, currency, count, (cents/100).toFixed(2), (cents/count/100).toFixed(2)])
        row.insertCell().textContent = cell;
    }
    const totals = new Map();
    for (const {currency, cents, count} of groups.values()) {
      const sum = totals.get(currency) || {cents:0, count:0};
      sum.cents += cents;
      sum.count += count;
      totals.set(currency, sum);
    }
    for (const [currency, {cents, count}] of totals) {
      const card = document.createElement('article');
      const amount = document.createElement('strong');
      amount.textContent = (cents/100).toFixed(2);
      card.append(currency + ' revenue', amount, count + ' orders');
      summary.append(card);
    }
    status.textContent = lines.length + ' orders loaded';
    table.hidden = false;
  } catch (error) {
    status.textContent = error.message;
  }
});
