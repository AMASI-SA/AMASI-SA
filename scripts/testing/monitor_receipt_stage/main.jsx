import React from 'react';
import {createRoot} from 'react-dom/client';
import {BrowserRouter,Route,Routes} from 'react-router-dom';
import ApprovedMonitoringCenter from '../../../frontend/src/pages/operational/ApprovedMonitoringCenter.jsx';

createRoot(document.getElementById('root')).render(
  <BrowserRouter>
    <Routes>
      <Route path="/operational-balances" element={<ApprovedMonitoringCenter/>}/>
      <Route path="*" element={<h1>الاختبار المعزول: وجهة غير معروفة</h1>}/>
    </Routes>
  </BrowserRouter>,
);
