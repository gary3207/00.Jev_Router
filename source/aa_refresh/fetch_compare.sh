# usage: run.sh n slugpair1 slugpair2 ...
n=$1; shift
arr=$(python -c "import json,sys;print(json.dumps(sys.argv[1:]))" "$@")
aside repl "
const P$n=$arr; const O$n={};
for (const p of P$n){ let t$n=null; try{ t$n=await openTab('https://artificialanalysis.ai/models/comparisons/'+p); for (let k=0;k<10;k++){ await sleep(3000); if (await page.evaluate(()=>document.querySelectorAll('table tr').length>5)) break; }
 O$n[p]=await page.evaluate(()=>({title:document.title, url:location.href, rows:[...document.querySelectorAll('table tr')].map(r=>[...r.querySelectorAll('th,td')].map(c=>c.innerText.trim()))}));
 }catch(e){O$n[p]={err:String(e)}} finally{ if(t$n) try{await closeTab(t$n)}catch(e){} } }
console.log('@@'+JSON.stringify(O$n));
" > aa/out_$n.txt 2>&1
echo done $n; wc -c aa/out_$n.txt
