import unittest
from app.services.directory_history import related


class DirectoryHistory(unittest.TestCase):
    def setUp(self):
        self.customers=[dict(id='a',company_name='Alpha'),dict(id='b',company_name='Beta')]
        self.contacts=[dict(id='x',customer_id='a',name='Sam'),dict(id='y',customer_id='b',name='Sam')]
        self.supplier=dict(id='s',name='Supply')
        self.jobs=[dict(id='1',customer_id='a',contact='Sam',job_number='J1'),
                   dict(id='2',customer_id='b',contact='Sam',job_number='J2'),
                   dict(id='3',customer_id='a',contact='Pat',job_number='J3')]
        self.docs=[dict(job_id='1',number='I1',type='invoice'),dict(job_id='2',number='I2',type='invoice'),
                   dict(customer='Alpha',number='E1',type='estimate'),dict(job_id='1',number='foreign',type='invoice',platform='sdc')]
        self.orders=[dict(id='P1',supplier_id='s',job_id='1'),dict(id='P2',supplier_id='other',job_id='2')]
        self.payments=[dict(direction='received',party='Alpha',reference_id='I1',amount='25'),
                       dict(direction='received',party='Beta',reference_id='I1',amount='45'),
                       dict(direction='sent',party='Supply',reference_id='B1',amount='15')]

    def history(self,kind,row,locked=False):
        return related(kind,row,self.customers,self.contacts,[self.supplier],self.jobs,self.docs,self.orders,
                       None if locked else self.payments,[])

    def test_contact_scopes_jobs_documents_and_payments(self):
        r=self.history('contact',self.contacts[0])
        self.assertEqual([j['id'] for j in r['jobs']],['1'])
        self.assertEqual([d['number'] for d in r['documents']],['I1'])
        self.assertEqual([p['amount'] for p in r['payments']],['25'])
        self.assertEqual([o['id'] for o in r['orders']],['P1'])

    def test_customer_and_locked_ledger(self):
        r=self.history('customer',self.customers[0],True)
        self.assertEqual([d['number'] for d in r['documents']],['I1','E1'])
        self.assertNotIn('payments',r)

    def test_supplier_and_ambiguous_matches(self):
        r=self.history('supplier',self.supplier)
        self.assertEqual([j['id'] for j in r['jobs']],['1'])
        self.assertEqual([p['amount'] for p in r['payments']],['15'])
        self.contacts.append(dict(id='other',customer_id='a',name='Sam'))
        self.assertEqual(self.history('contact',self.contacts[0])['jobs'],[])
        self.customers.append(dict(id='dup',company_name='Alpha'))
        self.assertEqual(self.history('customer',self.customers[0])['payments'],[])


if __name__=='__main__':
    unittest.main()
