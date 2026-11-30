"""Actual added sources, generation boundaries and immutable publication gates."""
import hashlib
import io
import json
from pathlib import Path
from types import SimpleNamespace
import zipfile

from pypdf import PdfReader
import pytest

from app.services import pds_technical_library as library
from app.services import pds_public_documents as public

ROOT=Path(__file__).resolve().parents[1]

def request(root,seed=None):
    return SimpleNamespace(state=SimpleNamespace(auth_user={'id':'604-reviewer'},auth_role='tech'),
        session={'active_platform':'pds'},app=SimpleNamespace(state=SimpleNamespace(
        data_dir=str(root),pds_technical_seed=str(seed or ROOT/'app/resources'))))

@pytest.fixture(scope='module')
def additions():
    paths=sorted((ROOT/'app/resources').glob('pds_technical_seed_604_*.zip'))
    assert len(paths)==4
    docs={};links=[]
    for path in paths:
        with zipfile.ZipFile(path) as z:
            manifest=json.loads(z.read('manifest.json'))
            assert manifest['schema_version']==1 and manifest['release']==604
            for d in manifest['documents']:
                assert d['id'] not in docs
                assert 'local_path' not in d and 'source_final_url' not in d and 'citation_refs' not in d
                docs[d['id']]={**d,'archive':path}
            links.extend(manifest['links'])
    return docs,links

def test_added_original_pdfs_and_physical_page_text_are_verified(additions):
    docs,links=additions
    assert len(docs)==40 and len(links)==129
    assert sum(d['page_count'] for d in docs.values())==909
    for digest,doc in docs.items():
        with zipfile.ZipFile(doc['archive']) as z:
            b=z.read(doc['pdf_path'])
            assert hashlib.sha256(b).hexdigest()==digest==doc['sha256']
            assert len(b)==doc['byte_size'] and b.startswith(b'%PDF-')
            assert len(PdfReader(io.BytesIO(b)).pages)==doc['page_count']
            pages=json.loads(z.read(doc['pages_path']))
            assert [p['page'] for p in pages]==list(range(1,doc['page_count']+1))
    for l in links:
        assert l['verification']=='verified' and l['applicability'] and l['evidence']
        assert all(1<=p<=docs[l['document_id']]['page_count'] for p in l['pages'])

def test_new_and_old_shards_merge_without_creating_runtime_data(tmp_path,additions):
    req=request(tmp_path)
    docs,links=library._seed(req)
    # The immutable 6.02/6.04 shards now coexist with the reviewed 6.06 increment.
    assert len(docs)==213 and len(links)==778
    assert len({(x['manufacturer'],x['part_number']) for x in links})==563
    assert not tmp_path.joinpath('pds_technical_library').exists()
    for key in [('Adams Rite','PS-EXIT'),('Schlage','900-4RL'),('Command Access','MLRK1-AR')]:
        result=library.search_for_moses(req,*key)
        assert result['items']
        assert all(l['manufacturer']==key[0] and l['part_number']==key[1] for d in result['items'] for l in d['links'])
    assert not library.search_for_moses(req,'Schlage','900-4RL-UNKNOWN')['items']

def test_seed_discovery_keeps_explicit_override_and_ignores_other_versions(tmp_path):
    for name in ['pds_technical_seed_602_01.zip','pds_technical_seed_604_01.zip',
                 'pds_technical_seed_604_bad.zip','pds_technical_seed_605_01.zip','private.zip']:
        (tmp_path/name).write_bytes(b'not opened by discovery')
    assert [p.name for p in library._seed_paths(request(tmp_path,tmp_path))]==[
        'pds_technical_seed_602_01.zip','pds_technical_seed_604_01.zip']
    override=tmp_path/'explicit-test-fixture.zip'
    assert library._seed_paths(request(tmp_path,override))==[override]

def test_stanley_record_references_do_not_invent_catalog_products(tmp_path,additions):
    docs,links=additions
    assert not [l for l in links if l['manufacturer'] in ('Record','Stanley Access Technologies')]
    req=request(tmp_path)
    assert library.search_for_moses(req,'Record',query='HA8-LP')['items']
    assert library.search_for_moses(req,'Stanley Access Technologies',query='MC521')['items']
    assert not library.search_for_moses(req,'Record','HA8-LP')['items']
    assert not library.search_for_moses(req,'Stanley Access Technologies','313969')['items']
    assert not tmp_path.joinpath('parts_catalog.json').exists()

def test_archived_scan_limitations_are_preserved(additions):
    docs,_=additions
    archives=[d for d in docs.values() if d.get('source_class')=='public_archive_manufacturer_original']
    assert len(archives)==6
    scan=next(d for d in archives if d['document_number']=='203585')
    assert '1992' in (scan['revision']+' '+scan['publication_date'])
    assert scan['text_status']=='ocr_search_aid'
    assert 'dimensions' in (scan['notes']+' '+str(scan.get('extraction_quality',''))).lower()

def test_real_public_manifest_has_only_reviewed_catalog_mappings(additions):
    value=json.loads((ROOT/'app/resources/pds_public_documents_604.json').read_text())
    assert len(value['documents'])==117 and len(value['links'])==458
    docids={d['id'] for d in value['documents']}
    assert len(docids)==117
    for d in value['documents']:
        assert public._document(d,set(value['approved_source_hosts'])) is not None
    pairs={(l['manufacturer'],l['part_number']) for l in value['links']}
    assert len(pairs)==378
    for maker,number in pairs:
        result=public.documents_for_part(ROOT,maker,number)
        expected={l['document_id'] for l in value['links'] if l['manufacturer']==maker and l['part_number']==number}
        assert result['available'] and {d['id'] for d in result['documents']}==expected
        assert len(result['documents'])<=5
    docs,_=additions
    assert not docids & {d['id'] for d in docs.values() if d.get('source_class')=='public_archive_manufacturer_original'}
    assert public.documents_for_part(ROOT,'Schlage','F170 ACC 619')['documents']==[]
    assert public.documents_for_part(ROOT,'Adams Rite','4612EL-1')['documents']==[]

def doc(identifier,maker,models,origin='reviewed_seed'):
    return {'id':identifier,'manufacturer':maker,'models':models,'origin':origin}

def test_model_prefix_does_not_mix_mc521_and_mc521_pro():
    source=[doc('old','Stanley',['MC521']),doc('pro','Stanley',['MC521 PRO']),
            doc('shared','Stanley',['MC521','MC521 PRO'])]
    assert [d['id'] for d,_ in library._model_references(source,'Stanley MC521 PRO manual')]==['pro','shared']
    assert [d['id'] for d,_ in library._model_references(source,'Stanley MC521 manual')]==['old','shared']
    assert {d['id'] for d,_ in library._model_references(source,'MC521 and MC521 PRO manuals')}=={'old','pro','shared'}

def test_model_discovery_respects_named_manufacturer_and_private_uploads():
    source=[doc('s','Stanley',['MC521']),doc('r','Record',['HA8-LP']),
            doc('private','Stanley',['MC521'],'staff_upload')]
    assert library._model_references(source,'Record MC521 manual')==[]
    assert [d['id'] for d,_ in library._model_references(source,'Stanley MC521 manual')]==['s']
    assert library._model_references(source,'Stanley MC521-UNKNOWN manual')==[]

def test_moses_real_pro_reference_does_not_return_legacy_controller(tmp_path):
    reply=library.reference_reply(request(tmp_path),'Find Stanley MC521 PRO installation manuals')
    assert '204003' not in reply and 'Legacy MC521 sliding' not in reply
    assert 'MC521 PRO' in reply or 'MC521 Pro' in reply
    assert 'no exact catalog-part fit' in reply


def test_moses_named_manufacturer_applies_to_mapped_parts(tmp_path):
    req=request(tmp_path)
    for message in ('Record PS902 manual','BEA MLRK1-AR manual'):
        reply=library.reference_reply(req,message)
        assert '/api/documents/' not in reply
        assert 'do not have a verified document match' in reply


def test_moses_family_alias_cannot_override_pro_or_door_motion(tmp_path,additions):
    req=request(tmp_path)
    docs,_=additions
    by_number={d['document_number']:d['id'] for d in docs.values() if d['manufacturer']=='Stanley Access Technologies'}
    reply=library.reference_reply(req,'Stanley Magic-Swing MC521 PRO manual')
    assert by_number['204090'] in reply
    for number in ('204003','204027','203585','204066'):
        assert by_number[number] not in reply
    sliding=library.reference_reply(req,'Stanley MC521 PRO sliding installation manual')
    assert by_number['204066'] in sliding
    assert by_number['204090'] not in sliding


@pytest.mark.parametrize('model', ['MC521 PRO-X', 'Magic-Swing MC521 PRO-X',
                                  'Magic-Swing MC521-X', 'Magic-Swing iQ-X'])
def test_moses_unsupported_controller_qualifier_cannot_fall_back(tmp_path,model):
    reply=library.reference_reply(request(tmp_path),'Stanley '+model+' manual')
    assert '/api/documents/' not in reply
    assert 'do not have a verified document match' in reply
