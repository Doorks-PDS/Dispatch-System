"""5.97 review-only catalog import, deduplication, zero opening inventory."""
import json
from types import SimpleNamespace
from fastapi import HTTPException
import pytest
from app.routers import pds_catalog_import as imp
from app.routers import data
from tests.test_pds_parts_store_592 import request,seed


def test_csv_and_spreadsheet_mapping():
    blob=b'manufacturer,part_number,name,store_segment,starting_quantity,price,list_price_reference,supplier_rate\nSchlage,F10 ACC 619,Accent passage lever,residential,0,,89.00,\n'
    headers,rows=imp._rows_from_bytes(blob,'parts.csv')
    mapping=imp._mapping(headers,'parts')
    assert mapping['store_segment']=='store_segment'
    assert mapping['list_price_reference']=='list_price_reference'
    assert mapping['starting_quantity']=='starting_quantity'
    clean=imp._clean_row(rows[0],mapping,'parts')
    assert clean['store_segment']=='residential' and clean['starting_quantity']=='0'
    assert clean['price']=='' and clean['supplier_rate']==''


def test_zero_inventory_guard_and_no_fabricated_part_numbers():
    fields={'manufacturer':'Schlage','name':'Accent','store_segment':'residential','starting_quantity':'6'}
    with pytest.raises(ValueError,match='zero'):imp._clean_row(fields,{k:k for k in fields},'parts')
    fields['starting_quantity']='0';fields['name']='Controller inquiry';fields['manufacturer']='Horton'
    row=imp._clean_row(fields,{k:k for k in fields},'parts')
    assert row.get('part_number','')==''


def test_duplicate_preview_no_write(tmp_path,monkeypatch):
    _,path=seed(monkeypatch,tmp_path)
    before=path.read_bytes()
    req=request(tmp_path)
    doc={'kind':'parts','headers':['manufacturer','part_number','name','store_segment','starting_quantity'],
         'rows':[
          {'manufacturer':'Von Duprin','part_number':'VD-987','name':'Existing','store_segment':'commercial','starting_quantity':'0'},
          {'manufacturer':'Schlage','part_number':'F10 ACC 619','name':'New residential lever','store_segment':'residential','starting_quantity':'0'},
          {'manufacturer':'Schlage','part_number':'F10 ACC 619','name':'Duplicate residential lever','store_segment':'residential','starting_quantity':'0'},
         ]}
    result=imp._inspect(req,doc,{k:k for k in doc['headers']},{})
    assert result['counts']=={'new':1,'existing':1,'duplicate_in_upload':1,'invalid':0}
    assert path.read_bytes()==before


def test_customer_column_aliases():
    m=imp._mapping(['Company Name','Phone','ZIP','Email'],'customers')
    assert m=={'Company Name':'company_name','Phone':'phone_number','ZIP':'zip_code','Email':'email'}


def test_review_required(tmp_path,monkeypatch):
    _,path=seed(monkeypatch,tmp_path)
    req=request(tmp_path)
    with pytest.raises(HTTPException):imp.commit(req,imp.Commit(token='0'*32, mapping={'manufacturer':'manufacturer'}))
