/* Build the REAL monitoring component, not a simulated React copy. Never deploy. */
'use strict';
const fs=require('node:fs'),path=require('node:path'),crypto=require('node:crypto');
const {createRequire}=require('node:module');
const {pathToFileURL}=require('node:url');
const root=path.resolve(__dirname,'../../..');
const req=createRequire(path.join(root,'frontend/package.json'));
const out=process.env.MONITOR_RECEIPT_STAGE_OUTPUT;
if(!out||!path.isAbsolute(out)||path.resolve(out)===root||path.resolve(out).startsWith(root+path.sep))
  throw Error('Repo-external absolute staging path required');
(async()=>{
  fs.mkdirSync(out,{recursive:true});
  const {build,transformWithOxc}=await import(pathToFileURL(req.resolve('vite')).href);
  const {default:react}=await import(pathToFileURL(req.resolve('@vitejs/plugin-react')).href);
  const jsxLoader={name:'stage-legacy-jsx',enforce:'pre',async transform(code,id){
    if(!/\/src\/.*\.js$/.test(id)||id.includes('.test.js'))return null;
    return transformWithOxc(code,id,{lang:'jsx'});
  }};
  await build({configFile:false,root:__dirname,plugins:[jsxLoader,react()],
    resolve:{alias:[
      {find:/^react$/,replacement:req.resolve('react')},
      {find:'react/jsx-runtime',replacement:req.resolve('react/jsx-runtime')},
      {find:'react-dom/client',replacement:req.resolve('react-dom/client')},
      {find:'react-router-dom',replacement:req.resolve('react-router-dom')}
    ]},
    define:{'process.env.NODE_ENV':'"production"','process.env.REACT_APP_BACKEND_URL':'""'},
    build:{outDir:path.join(out,'dist'),emptyOutDir:true,sourcemap:false}
  });
  const original=[
    'frontend/src/pages/operational/ApprovedMonitoringCenter.jsx',
    'frontend/src/pages/operational/ApprovedMonitoringCenterOrderParties.jsx',
    'frontend/src/pages/operational/ApprovedMonitoringCenterSavedParties.jsx',
    'frontend/src/pages/operational/ApprovedMonitoringCenterParties.css',
    'frontend/src/pages/operational/SettlementReceiptPreview.jsx',
    'frontend/src/pages/operational/operationalMonitoringApi.js',
    'frontend/src/pages/operational/approvedMonitoring.css',
    'backend/operational_monitoring_routes.py',
    'backend/operational_monitor_order_parties.py',
    'backend/operational_monitor_party_groups.py',
    'backend/operational_monitor_party_identity.py',
    'backend/operational_web_page_policy.py',
    'scripts/testing/monitor_receipt_stage/main.jsx',
    'scripts/testing/monitor_receipt_stage/browser.cjs',
    'scripts/testing/monitor_receipt_stage/build.cjs',
  ];
  fs.writeFileSync(path.join(out,'source-manifest.json'),JSON.stringify({
    synthetic_only:true,original_source_files:original.length,
    sha256:Object.fromEntries(original.map(f=>[f,crypto.createHash('sha256').update(fs.readFileSync(path.join(root,f))).digest('hex')]))
  },null,2));
})().catch(error=>{console.error(error);process.exitCode=1});
