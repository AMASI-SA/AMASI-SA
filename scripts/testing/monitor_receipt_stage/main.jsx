import React from 'react';
import {createRoot} from 'react-dom/client';
import {BrowserRouter,Route,Routes} from 'react-router-dom';
import ApprovedMonitoringCenter from '../../../frontend/src/pages/operational/ApprovedMonitoringCenter.jsx';

createRoot(document.getElementById('root')).render(
  <div>
    <div style={{background:'#fff3de',padding:'12px',textAlign:'center',
      fontFamily:'Tahoma,sans-serif',fontWeight:700}}>
      بيئة اختبار اصطناعية فقط — ليست بيانات أماسي الفعلية
    </div>
    <BrowserRouter>
    <Routes>
      <Route path="/operational-balances" element={<ApprovedMonitoringCenter sessionScope={'a'.repeat(64)} permissionVersion={1}/>}/>
      <Route path="*" element={<h1>الاختبار المعزول: وجهة غير معروفة</h1>}/>
    </Routes>
    </BrowserRouter>
  </div>,
);
