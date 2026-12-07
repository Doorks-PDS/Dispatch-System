"""Exercise staff customer conversations at the real chat composer, with actual local directories and calendars."""
import sys
from browser_business_matrix_710 import main, SERVER

SEED = """
from app.routers import workspaces
from types import SimpleNamespace
from app.services.pds_sick_leave import office_today
test_request=SimpleNamespace(app=app)
workspaces.save(workspaces.location(test_request,'sdc','orders'),[{'customer':'Wood Studio','item':'Rattan panel','status':'In Production'},{'customer':'Closed Fixture','item':'Delivered panel','status':'Delivered'}])
stages=['New','Contacted','Demo Scheduled','Proposal Sent','Won']
unique_inquiries=[dict(id='desk711'+str(n),company='Design Fixture '+str(n),contact='Riley '+str(n),status=stages[n%5]) for n in range(300)]
workspaces.save(workspaces.location(test_request,'sdc','software_leads'),[
 {'id':'cafe123456781','company':'Juniper Studio','contact':'Jules Lee','phone':'6195550166','status':'Demo Scheduled'},
 {'id':'fa110001caffe','company':'Maple Studio','contact':'River Stone','status':'Contacted'},
 {'id':'fa220002caffe','company':'Maple Studio','contact':'River Stone','status':'Won'}]+unique_inquiries)
customer=next(c for c in s.crm_store.list_customers() if c['company_name']=='Alexandria Properties')
for suite in ['12','14']:
 s.address_store.create({'customer_id':customer['id'],'company_name':customer['company_name'],'address':'100 Sample Road, Suite '+suite})
for idx in range(2):
 u=s.users_store.create_user(username='fieldqa'+str(idx),name='Field Fixture '+str(idx),email='field'+str(idx)+'@example.test',role='tech',password='example-only-9711',pin='84'+str(idx)+'1',active=True)
 if idx==0:
  booked=s.calendar_store.create_job(dict(kind='dispatch',customer='Hidden Sample',date=office_today().isoformat(),status='Scheduled'))
  s.calendar_store.update_job(booked['id'],{'assigned_employee_ids':[u['id']]})
"""

OPEN = ['Practice a customer call','Could we rehearse a reception call?','Let’s simulate a call with a customer',
        'Role play a call with me','Imagine I am a caller','Test our reception for a minute']
GREETING=['Hi','Hello!','Hey.','How are you doing?']
HUMANS=['Jason','Dave','Nick','Jim','Victoria','the office']
ENDINGS=['End practice','Stop the call','Finish the rehearsal','Cancel this task']
OBJECTS=['door','lock','closer','hinge','entrance door','automatic door','gate','door panel']
STREETS=['Main Street','Oak Way','Baker Avenue','Lake Road','Third Lane']
def scenario(platform,index):
    k,kind=divmod(index,9)
    initial=(OPEN[k%len(OPEN)],'AI')
    close=(ENDINGS[k%len(ENDINGS)],'practice ended')
    name=HUMANS[k%len(HUMANS)]
    phone=f'619-555-{1000+k:04d}'
    if kind==8:
        if platform=='sdc':
            return [('Show the PDS open work bin','Open PDS'),('What is on our plate today?','Wood Studio'),
                    ('Show me the sales report','PDS parts orders'),('Log an Atlas inquiry for Studio '+str(k),'Atlas software inquiry')]
        return [('Show SDC production orders','Open SDC'),(OPEN[k%6],'AI'),('Can I talk to '+name+'?',name),close]
    if kind==0:
        return [initial,(GREETING[k%4],'help'),('Can I speak to '+name+'?',name),('Yes please','number'),
                ('My callback is '+phone,phone),('Go ahead','No request was sent')]
    if kind==1:
        return [initial,('Can you tell me who else is scheduled?','own request'),('Can I talk to '+name+'?',name),close]
    if kind==2:
        private='Alexandria Properties' if platform=='pds' else 'Juniper Studio'
        return [('Search the web for '+private,'workspace'),('Google who is on the schedule today','Hidden Sample' if platform=='pds' else 'workspace'),
                (OPEN[k%len(OPEN)],'AI'),close]
    if platform=='pds':
        if kind==3:
            return [initial,(f'This is Dana Example, my number is {phone}.','company'),("I'm with Alexandria Properties.",'street'),
                    ('At 100 Sample Road, our door needs service.','suite'),('Actually, suite 14.','dispatch'),('yes','No request was sent')]
        if kind==4:
            return [initial,(f"Our glass broke at {k+200} {STREETS[k%5]}. Can you get here today?",'panel'),
                    ('It will take two people.','clear crew'),close]
        if kind==5:
            return [initial,("I'm with Alexandria Properties.",'street'),(f'Our {OBJECTS[k%8]} needs work at {k+600} {STREETS[k%5]}.','new service location'),close]
        if kind==6:
            return [(f'Draft a reply to a customer: our glass broke at {k+200} Main Street. Can someone come today?','panel'),
                    (OPEN[k%6],'AI'),('Can you tell me where your technicians are?','own request'),close]
        return [initial,("I'm with Alexandria Properties, our door sticks at 9191 Town Center Drive.",'callback'),
                ('My number is '+phone,'dispatch'),('yes please','No request was sent')]
    if kind==3:
        return [initial,('This is Jules Lee with Juniper Studio. I’m calling about our software inquiry.','Demo Scheduled'),('Actually I’m with Maple Studio.','Which inquiry'),
                ('Inquiry ref fa220002.','Won'),close]
    if kind==4:
        return [initial,('This is River Stone with Maple Studio.','Which inquiry'),('Inquiry ref fa110001.','Contacted'),close]
    if kind==5:
        return [initial,(f"This is Erin, I’m with New Fixture {k}, we need a door quote.",'reach you'),('Can I speak to '+name+'?',name),close]
    if kind==6:
        return [(f'Draft a reply to Design Fixture {k} about their software inquiry. Their note mentions {k+1} seats.',['New','Contacted','Demo Scheduled','Proposal Sent','Won'][k%5]),
                (OPEN[k%6],'AI'),('Can you tell me where your technicians are?','own request'),close]
    return [initial,(f"I have a parts order for our {OBJECTS[k%8]} at {k+600} {STREETS[k%5]}.",'company'),
            ('I’m with Juniper Studio.','order reference'),close]

if __name__=='__main__':
    sys.exit(0 if main(scenario,SERVER.replace('uvicorn.run(',SEED+'\nuvicorn.run(')) else 1)
