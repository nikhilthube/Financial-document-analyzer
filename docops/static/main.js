const $=id=>document.getElementById(id);
const state={token:"",user:null,doc:null,offset:0,next:null,preview:null,session:0,detail:0,queue:0,recon:0,auth:0};
const FIELDS={
  invoice:["invoice_number","po_number","vendor","currency","total","invoice_date","due_date"],
  contract:["title","contract_number","counterparty","effective_date","expiry_date","governing_law","contract_value","currency"],
};
function element(tag,text,cls){
  const e=document.createElement(tag);
  e.textContent=text;
  if(cls)e.className=cls;
  return e;
}
function status(text,error=false){
  $("status").textContent=text;
  $("status").classList.toggle("error",error);
}
async function api(path,options={}){
  const session=state.session;
  const response=await fetch(path,{...options,headers:{...options.headers,Authorization:"Bearer "+state.token}});
  if(session!==state.session)throw Object.assign(new Error("Workspace changed."),{stale:true});
  if(!response.ok){
    let message="Request failed ("+response.status+").";
    try{
      const {detail}=await response.json();
      if(typeof detail==="string")message=detail;
      else if(Array.isArray(detail))message=detail.map(row=>row.field?row.field+": "+row.message:row.msg).filter(Boolean).join("; ")||message;
    }catch{}
    throw new Error(message);
  }
  return response;
}
async function act(fn){
  try{await fn();}catch(e){if(!e.stale)status(e.message,true);}
}
function clearPreview(){
  if(state.preview)URL.revokeObjectURL(state.preview);
  state.preview=null;$("preview").hidden=true;$("preview").removeAttribute("src");
}
function clearDetail(){
  state.detail++;state.doc=null;clearPreview();
  $("detail").hidden=true;$("note").value="";$("source-confirm").checked=false;
  $("decision").value="verify";$("page").value=1;
  for(const id of ["doc-title","evidence","field-editor","audit"])$(id).replaceChildren();
}
function logout(){
  state.session++;state.auth++;state.queue++;state.recon++;
  state.token="";state.user=null;state.offset=0;state.next=null;
  clearDetail();$("queue").replaceChildren();$("reconciliation").replaceChildren();
  $("upload").reset();$("reconcile").reset();$("filter").value="";$("workspace").hidden=true;
  $("disconnect").hidden=true;$("token").value="";$("identity").textContent="Token cleared.";
}
$("connect").onsubmit=e=>{
  e.preventDefault();
  const token=$("token").value;
  const auth=++state.auth;
  act(async()=>{
    const response=await fetch("/v1/me",{headers:{Authorization:"Bearer "+token}});
    if(auth!==state.auth)return;
    if(!response.ok)throw new Error("Token rejected.");
    const user=await response.json();
    if(auth!==state.auth)return;
    logout();state.token=token;state.user=user;
    $("identity").textContent=user.actor+" · "+user.role;
    $("workspace").hidden=false;$("disconnect").hidden=false;$("upload-card").hidden=user.role!=="operator";
    await loadQueue(true);status("Connected.");
  });
};
$("disconnect").onclick=()=>{logout();status("Disconnected.");};

async function loadQueue(reset=false){
  if(reset)state.offset=0;
  const sequence=++state.queue;
  const params=new URLSearchParams({offset:String(state.offset)});
  if($("filter").value)params.set("status",$("filter").value);
  const data=await (await api("/v1/documents?"+params)).json();
  if(sequence!==state.queue)return;
  $("queue").replaceChildren();state.next=data.next_offset;
  $("next").hidden=state.next===null;
  if(!data.items.length)$("queue").append(element("p","No matching documents."));
  for(const row of data.items){
    const b=element("button",row.name+" · "+row.kind+" · "+row.status,"queue-btn");
    b.type="button";b.onclick=()=>act(()=>openDoc(row.id));$("queue").append(b);
  }
}
$("refresh").onclick=()=>act(()=>loadQueue(true));
$("filter").onchange=$("refresh").onclick;
$("next").onclick=()=>act(async()=>{if(state.next!==null){state.offset=state.next;await loadQueue();}});
$("upload").onsubmit=e=>{
  e.preventDefault();const form=e.currentTarget;
  act(async()=>{
    const b=form.querySelector("button");b.disabled=true;
    try{
      const row=await (await api("/v1/documents",{method:"POST",body:new FormData(form)})).json();
      form.reset();
      await loadQueue(true);await openDoc(row.id);
      status(row.duplicate?"This file already exists. Opened the existing record.":row.enqueued?"Document queued. Refresh its status after the worker runs.":"Saved. The queue service is unavailable; retry processing after it returns.");
    }finally{b.disabled=false;}
  });
};
async function openDoc(id){
  clearDetail();
  const sequence=state.detail;
  const row=await (await api("/v1/documents/"+encodeURIComponent(id))).json();
  if(sequence!==state.detail)return;
  state.doc=row;$("detail").hidden=false;
  $("retry").hidden=state.user.role!=="operator"||!["queued","failed","processing"].includes(row.status);
  $("doc-title").append(element("strong",row.name+" · "+row.status),element("p","ID: "+row.id));
  const ex=row.extraction;
  if(ex){
    $("doc-title").append(element("p","Evidence coverage score: "+Math.round(ex.confidence*100)+" / 100"));
    if(ex.missing.length)$("doc-title").append(element("p","Missing: "+ex.missing.join(", ")));
    for(const hint of ex.warnings)$("doc-title").append(element("p",hint));
  }
  if(row.error)$("doc-title").append(element("p",row.error));
  if(row.duplicate_candidates.length)$("doc-title").append(element("p","Possible duplicates: "+row.duplicate_candidates.join(", ")));
  const editable=row.status==="needs_review"&&state.user.role==="reviewer";
  $("review-controls").hidden=!editable;
  const values=row.verified_fields||ex?.fields||{};
  for(const key of FIELDS[row.kind]){
    const label=element("label",key.replaceAll("_"," "));
    const field=document.createElement("input");
    field.name=key;field.value=values[key]||"";field.maxLength=250;field.readOnly=!editable;label.append(field);
    $("field-editor").append(label);
  }
  $("page").max=ex?.page_count??20;
  for(const evidence of ex?.evidence??[]){
    const block=element("div","","evidence");
    block.append(element("strong",evidence.field+" · Page "+evidence.page+" · "+evidence.method+" · "+Math.round(evidence.score*100)),
                 element("p",evidence.value+" | "+evidence.quote));
    $("evidence").append(block);
  }
  for(const e of row.events)$("audit").append(element("p",e.at+" · "+e.actor+" · "+e.event+(e.data.note?" · "+e.data.note:"")));
}
$("reload-doc").onclick=()=>act(async()=>{if(state.doc)await openDoc(state.doc.id);});
$("retry").onclick=()=>act(async()=>{
  const id=state.doc.id;
  const j=await (await api("/v1/documents/"+id+"/retry",{method:"POST"})).json();
  await openDoc(id);await loadQueue(true);status(j.enqueued?"Processing queued.":"Saved; queue service is still unavailable.");
});
$("open-page").onclick=()=>act(async()=>{
  const sequence=state.detail;
  const response=await api("/v1/documents/"+state.doc.id+"/pages/"+Number($("page").value||1));
  const image=await response.blob();
  if(sequence!==state.detail)return;
  clearPreview();
  state.preview=URL.createObjectURL(image);$("preview").src=state.preview;$("preview").hidden=false;
});
$("review").onsubmit=e=>{
  e.preventDefault();
  act(async()=>{
    const row=state.doc,decision=$("decision").value;
    const fields=Object.fromEntries([...$("field-editor").querySelectorAll("input")].filter(x=>x.value.trim()).map(x=>[x.name,x.value.trim()]));
    await api("/v1/documents/"+row.id+"/review",{
      method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({version:row.version,decision,fields,note:$("note").value,checked_source:$("source-confirm").checked}),
    });
    await openDoc(row.id);await loadQueue(true);status("Review recorded.");
  });
};
function save(blob,name){
  const url=URL.createObjectURL(blob), link=document.createElement("a");link.href=url;link.download=name;
  document.body.append(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
}
async function download(format){
  let offset=0;
  do{
    const r=await api("/v1/exports?format="+format+"&offset="+offset);
    save(await r.blob(),"verified-documents-"+offset+"."+format);
    const next=r.headers.get("X-Next-Offset");
    offset=next===null?null:Number(next);
    if(offset!==null){status("Exported first 200 records. Use the API export endpoint with offset "+offset+" for more.");return;}
  }while(offset!==null);
}
$("export-json").onclick=()=>act(()=>download("json"));
$("export-csv").onclick=()=>act(()=>download("csv"));
$("reconcile").onsubmit=e=>{
  e.preventDefault();const form=e.currentTarget;
  act(async()=>{
    const sequence=++state.recon;
    const body=new FormData(form);body.set("document_ids",JSON.stringify($("invoice-ids").value.split(",").map(x=>x.trim()).filter(Boolean)));
    const batch=await (await api("/v1/reconcile",{method:"POST",body})).json();
    if(sequence!==state.recon)return;
    $("reconciliation").replaceChildren();
    for(const row of batch.items)$("reconciliation").append(element("p",row.invoice_number+" · "+(row.matched?"Matched":row.issues.join("; "))));
    const b=element("button","Download reconciliation CSV");b.type="button";
    b.onclick=()=>save(new Blob([batch.csv],{type:"text/csv"}),"reconciliation.csv");$("reconciliation").append(b);
  });
};
