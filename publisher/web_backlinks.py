# Make Back links work in phone/browser viewers: bake Back pills into page content
# inside a print-off optional content group, and convert named dests to explicit ones.
import sys, pypdf
from pypdf.generic import *
src,dst=sys.argv[1],sys.argv[2]
w=pypdf.PdfWriter(clone_from=pypdf.PdfReader(src))
root=w._root_object
dests=root['/Dests'].get_object()
oc=DictionaryObject({NameObject('/Type'):NameObject('/OCG'),NameObject('/Name'):TextStringObject('Back links (screen only)'),
 NameObject('/Usage'):DictionaryObject({NameObject('/Print'):DictionaryObject({NameObject('/PrintState'):NameObject('/OFF')}),
  NameObject('/View'):DictionaryObject({NameObject('/ViewState'):NameObject('/ON')})})})
ocref=w._add_object(oc)
new_oc=DictionaryObject({NameObject('/OCGs'):ArrayObject([ocref]),
 NameObject('/D'):DictionaryObject({NameObject('/ON'):ArrayObject([ocref]),NameObject('/AS'):ArrayObject([
  DictionaryObject({NameObject('/Event'):NameObject('/Print'),NameObject('/OCGs'):ArrayObject([ocref]),NameObject('/Category'):ArrayObject([NameObject('/Print')])})])})})
if '/OCProperties' in root:
 # Preserve existing screen-only or print layers, such as a non-printing print tip.
 existing=root['/OCProperties'].get_object()
 existing.setdefault(NameObject('/OCGs'),ArrayObject()).get_object()
 existing['/OCGs'].get_object().append(ocref)
 default=existing['/D'].get_object()
 default.setdefault(NameObject('/ON'),ArrayObject())
 default['/ON'].get_object().append(ocref)
 default.setdefault(NameObject('/AS'),ArrayObject())
 default['/AS'].get_object().append(new_oc['/D']['/AS'][0])
else:
 root[NameObject('/OCProperties')]=new_oc
baked=fixed=0
for p in w.pages:
    ann=p.get('/Annots')
    if not ann: continue
    keep=ArrayObject(); ops=[]
    res=p['/Resources'].get_object()
    if '/XObject' not in res: res[NameObject('/XObject')]=DictionaryObject()
    xo=res['/XObject'].get_object()
    if '/Properties' not in res: res[NameObject('/Properties')]=DictionaryObject()
    res['/Properties'].get_object()[NameObject('/OCBack')]=ocref
    for ref in ann:
        a=ref.get_object()
        if a['/Subtype']=='/Stamp' and a.get('/Name')=='/Vet2VetBackPill':
            n=NameObject(f'/BackPill{baked}'); xo[n]=a['/AP']['/N'].indirect_reference if hasattr(a['/AP']['/N'],'indirect_reference') and a['/AP']['/N'].indirect_reference else a['/AP'].raw_get('/N')
            x0,y0=float(a['/Rect'][0]),float(a['/Rect'][1])
            ops.append(f'q 1 0 0 1 {x0:.3f} {y0:.3f} cm {n} Do Q'); baked+=1
            continue
        if a['/Subtype']=='/Link':
            d=a.get('/Dest')
            if d is None and '/A' in a and a['/A'].get('/S')=='/GoTo': d=a['/A']['/D']
            if isinstance(d,(str,NameObject,TextStringObject)) and str(d) in dests:
                arr=dests[str(d)].get_object()
                a[NameObject('/Dest')]=ArrayObject([arr[0],NameObject('/XYZ'),arr[2],arr[3],NumberObject(0)])
                if '/A' in a: del a['/A']
                fixed+=1
        keep.append(ref)
    p[NameObject('/Annots')]=keep
    if ops:
        cs=StreamObject(); cs.set_data(('\n/OC /OCBack BDC\n'+'\n'.join(ops)+'\nEMC\n').encode())
        pre=StreamObject(); pre.set_data(b'q\n'); post=StreamObject(); post.set_data(b'\nQ\n')
        c=p['/Contents']; arr=c if isinstance(c,ArrayObject) else ArrayObject([p.raw_get('/Contents')])
        p[NameObject('/Contents')]=ArrayObject([w._add_object(pre)]+list(arr)+[w._add_object(post),w._add_object(cs)])
w.write(dst); print('baked',baked,'links fixed',fixed)
