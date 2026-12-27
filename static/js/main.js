/* boot */
'use strict';
(function () {
  if (BJ.solo) { document.body.classList.add('solo'); document.title = { dps: 'DPS-150', o2: '2C23T', cam: 'Microscope' }[BJ.solo] + ' — Bench Journal'; }
  BJ.setView(BJ.solo || BJ.view.mode || 'all');
  BJ.setDrawer(!!BJ.view.drawer && !BJ.solo, BJ.view.dtab || 'tl');
  BJ.emit('disconnect');  // keep writes disabled until the first instrument state arrives
  BJ.connect();
})();
