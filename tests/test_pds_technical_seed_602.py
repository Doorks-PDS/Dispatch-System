"""Release-data gates: actual PDF bytes, model boundaries and cited retrieval."""
import gc
import hashlib
import io
import json
from pathlib import Path
from types import SimpleNamespace
import zipfile

import pytest
from pypdf import PdfReader
from app.services import pds_technical_library as library

ROOT=Path(__file__).resolve().parents[1]

@pytest.fixture(scope='module')
def seed():
    paths=sorted((ROOT/'app/resources').glob('pds_technical_seed_602_*.zip'))
    assert len(paths)==15,'Install all reviewed 6.02 document shards'
    documents={};links=[]
    for path in paths:
        with zipfile.ZipFile(path) as archive:
            m=json.loads(archive.read('manifest.json'))
            assert m['schema_version']==1 and m['release']==602
            catalog={tuple(x) for x in m['catalog_part_keys']}
            for link in m['links']:
                assert (link['manufacturer'],link['part_number']) in catalog
            for doc in m['documents']:
                assert doc['id'] not in documents,'PDF stored more than once'
                documents[doc['id']]={**doc,'archive':path}
            links.extend(m['links'])
    return documents,links

def test_all_original_pdfs_match_hash_pages_and_extract_index(seed):
    documents,links=seed
    assert len(documents)==152
    assert len(links)==507
    assert sum(d['page_count'] for d in documents.values())==2030
    for identifier,doc in documents.items():
        with zipfile.ZipFile(doc['archive']) as archive:
            payload=archive.read(doc['pdf_path'])
            assert len(payload)==doc['byte_size']
            assert hashlib.sha256(payload).hexdigest()==identifier==doc['sha256']
            assert payload.startswith(b'%PDF-')
            reader=PdfReader(io.BytesIO(payload))
            assert len(reader.pages)==doc['page_count']
            del reader,payload
            texts=json.loads(archive.read(doc['pages_path']))
            assert [p['page'] for p in texts]==list(range(1,doc['page_count']+1))
            assert all(isinstance(p['text'],str) for p in texts)
        gc.collect()
    for link in links:
        assert link['verification']=='verified'
        assert link['applicability'] and link['evidence']
        assert all(type(p)is int and 1<=p<=documents[link['document_id']]['page_count'] for p in link['pages'])

def test_revision_boundaries_and_deliberately_unmapped_parts(seed):
    documents,links=seed
    covered={(x['manufacturer'],x['part_number']) for x in links}
    assert len(covered)==398
    for key in [('BEA','10IRA'),('Genie','36046R.S'),('Genie','30257T.S'),('Genie','36179R.S'),('Ghost Controls','GDBDK'),('Ghost Controls','RXA3AA'),('CRL','201060'),('CRL','201570')]:
        assert key not in covered,key
    for number in ['NDC100','NDC101LH','NDC101RH','NDC101LH15','NDC101RH15']:
        assert any(l['manufacturer']=='CRL' and l['part_number']==number and 82 in l['pages'] and l['relation']=='family_reference' for l in links)
    kits={x['part_number'] for x in links if x['manufacturer']=='Command Access' and x['part_number'].startswith('MLRK1-')}
    assert len(kits)==23
    for l in links:
        if l['manufacturer']=='LiftMaster' and l['part_number']=='HDSL24UL':
            assert 'UL325' not in documents[l['document_id']]['title'].upper(), 'Excluded BLDC operator must not inherit the 2022 UL325 guide'

def request(tmp_path):
    return SimpleNamespace(state=SimpleNamespace(auth_user={'id':'seed-test','name':'Seed Test'},auth_role='tech'),
        session={'active_platform':'pds'},app=SimpleNamespace(state=SimpleNamespace(data_dir=str(tmp_path),pds_technical_seed=str(ROOT/'app/resources'))))

def test_real_model_lookup_and_page_citation_use_original_document(tmp_path):
    req=request(tmp_path)
    for maker,number in [('Command Access','MLRK1-AR'),('CRL','NDC101RH'),('LiftMaster','LA400PKGUL'),('Genie','42869R')]:
        result=library.search_for_moses(req,maker,number)
        assert result['items'],(maker,number)
        for doc in result['items']:
            assert all(l['manufacturer']==maker and l['part_number']==number for l in doc['links'])
            page=doc['links'][0]['pages'][0]
            text=library.page_text(req,doc['id'],[page],for_moses=True)
            assert text['pages'][0]['citation_url'].endswith('/file#page='+str(page))
            assert text['document']['document_type']==doc['document_type']
    assert not library.search_for_moses(req,'Command Access','MLRK1-VD-UNKNOWN')['items']
    assert not library.search_for_moses(req,'BEA','MLRK1-AR')['items']
    assert not (tmp_path/'pds_technical_library').exists(),'Read-only seed retrieval must not create an upload database'

def test_generic_catalog_context_is_bounded_without_changing_exact_matches(tmp_path):
    req=request(tmp_path)
    result=library.search_for_moses(req,'CRL',query='')
    assert result['items']
    for doc in result['items']:
        assert len(doc['links'])<=20
        assert doc['total_links']>=len(doc['links'])
    exact=library.search_for_moses(req,'CRL','NDC100')
    assert any(l['part_number']=='NDC100' for d in exact['items'] for l in d['links'])
