/* boot */
'use strict';
(function () {
  if (BJ.solo) { document.body.classList.add('solo'); document.title = { dps: 'DPS-150', o2: '2C23T', cam: 'Microscope' }[BJ.solo] + ' — Bench Journal'; }
  BJ.setView(BJ.solo || BJ.view.mode || 'all');
  if (BJ.view.drawer && !BJ.solo) BJ.setDrawer(true, BJ.view.dtab || 'tl');
  BJ.connect();
})();
