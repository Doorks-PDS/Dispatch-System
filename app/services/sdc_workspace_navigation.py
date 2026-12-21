"""Read-only Atlas destinations. Only server-recorded choices resolve a follow-up."""
import re

from app.services import assistant_teaching, office_conversation

# No arbitrary routes, URLs, file paths or command text from the prompt.
PAGES = {
    'atlas': ('sdc_atlas_storefront', 'Atlas storefront', 'Preview software and training as a customer.'),
    'doors': ('sdc_storefront', 'Door storefront', 'Preview the public door catalog.'),
    'courses': ('sdc_learning', 'Atlas Learning', 'Browse course descriptions, team options and checkout.'),
    'mine': ('sdc_my_learning', 'My Learning', 'Open your enrolled courses.'),
    'setup': ('sdc_learning_settings', 'Atlas Learning setup', 'Review course import and access options.'),
    'sales': ('sdc_software_inquiries', 'Software inquiries', 'Review software leads and customer inquiries.'),
    'products': ('sdc_products', 'Products', 'Review the SDC product catalog.'),
    'business': ('sdc_business_hub', 'Business Hub', 'Open SDC business tools and documents.'),
    'settings': ('settings_home', 'Business settings', 'Review business preferences and office tools.'),
    'editor': ('platform_editor', 'Platform Editor', 'Organize internal workspace pages and modules.'),
    'files': ('sdc_project_files', 'Project files', 'Inspect the selected project and its draft files.'),
    'code': ('sdc_ai_coding', 'AI coding', 'Choose the project and describe a change for review.'),
    'terminal': ('sdc_terminal', 'Terminal', 'Review project tools and available commands.'),
}
PRIVATE = {'files','code','terminal'}
NAMES = {
    'atlas':r'(?:atlas|software|atlas software) (?:storefront|site|website|sales page|store)|public software page',
    'doors':r'(?:door|doors|sdc|saddleback(?: design co)?) (?:storefront|website|site|store|catalog)|doors',
    'courses':r'(?:atlas )?learning(?: (?:modules?|catalog|storefront|store|page|courses?))?|(?:atlas |training )?(?:courses|course catalog)|training modules',
    'mine':r'my (?:learning|courses|enrolled courses|training)',
    'setup':r'(?:(?:atlas )?learning|course|training) (?:setup|settings|checkout|import|installation|admin|management)',
    'sales':r'(?:atlas )?software (?:leads|inquiries|sales|requests)',
    'products':r'(?:sdc )?(?:products|product catalog|products list)',
    'business':r'(?:sdc )?business hub',
    'settings':r'(?:sdc |business |sdc business )?settings',
    'editor':r'(?:sdc )?(?:platform editor|workspace (?:editor|modules|layout)|platform modules|module editor)',
    'files':r'(?:my |the )?(?:software |website |site |web )?project files|code files|file editor',
    'code':r'ai coding(?: tools?)?|coding assistant|code editor',
    'terminal':r'(?:project |coding )?terminal',
    'sites':r'(?:public )?(?:storefronts?|websites?|sites?|store)',
    'modules':r'modules?|module settings',
    'design':r'(?:web(?:site)?|site) (?:design|development|building|builder|editor)(?: (?:workspace|tools?|studio|editor))?',
    'dev':r'(?:software|app|project|development|coding) (?:builder|building|development|studio|projects?|tools?|workspace)(?: tools?)?',
    'menu':r'(?:sdc |atlas )?(?:navigation|workspace tools|shortcuts)|where can (?:you|atlas) take me',
}
GROUPS = {
    'sites': ('Which storefront?',('atlas','doors','courses')),
    'modules': ('Learning courses or internal workspace modules?',('courses','editor','setup')),
    'design': ('Review a project before changing a website.',('files','code','atlas')),
    'dev': ('Choose a software project tool.',('code','files','terminal')),
    'menu': ('Choose an SDC workspace.',('business','settings','courses','atlas','files')),
}
PREFIX = re.compile(
    r"^(?:(?:hey |ok )?atlas[, ]+(?!(?:storefront|software|store|site|website)\b))?(?:(?:please|can you|could you|would you)[, ]+)*"
    r"(?:(?:open|find|show(?: me)?|go to|bring up|take me to|pull up|navigate to|"
    r"where(?:'s| is| are)|where (?:can|do) i (?:find|see|open|manage)|how (?:can|do) i (?:get to|open|find)) )?"
    r"(?:the |our )?")
ALIAS = {
    'atlas':r'(?:public |the )?software(?: one| site)?|atlas one',
    'doors':r'door(?:s| one| site)?',
    'courses':r'(?:public |learning )?(?:courses?|catalog)|training|learning one',
    'setup':r'(?:course )?(?:setup|import|settings)',
    'editor':r'(?:internal|workspace|platform)(?: one| modules)?',
    'files':r'files|project files',
    'code':r'coding|ai|ai coding',
}


def render(request, choices, title=None):
    visible=[key for key in choices if key in PAGES and (key not in PRIVATE or assistant_teaching.owner(request))]
    if not visible:
        return dict(workspace='sdc',read_only=True,matches=[],navigation=[],
                    answer='Project files and coding tools require the configured SDC owner account.')
    links=[]
    for key in visible:
        target,label,_=PAGES[key]
        link=dict(target=target,label=label)
        if key=='editor':
            link['group']='Business Hub'
        if key=='settings':
            link['area']='business'
        links.append(link)
    if len(visible)==1:
        title=PAGES[visible[0]][2]
        if len(choices)>1 and any(key in PRIVATE for key in choices):
            title+=' Project tools require the configured owner account.'
    return dict(workspace='sdc',read_only=True,matches=[],navigation=links,
                answer=title or 'Choose a destination.',sdc_navigation=visible)


def handle(request,payload):
    if (request.session.get('active_platform')!='sdc' or getattr(request.state,'auth_role',None)!='office_admin'
            or not getattr(request.state,'auth_user',None)
            or getattr(getattr(payload,'job_context',None),'job_id','') or getattr(payload,'task_context',None)):
        return
    text=' '.join(payload.message.casefold().replace('’',"'").split()).strip(' .!?')
    if len(text)>140 or re.search(r'\b(?:moses|pds)\b',text):
        return
    previous=getattr(request.state,'sdc_navigation',[]) if getattr(payload,'saved_thread',None) else []
    name=PREFIX.sub('',text,count=1).removesuffix(' please')
    if text=='which storefront':
        name='storefront'
    question=re.fullmatch(
        r"(?:(?:hey )?atlas[, ]+)?(?:where|how) (?:can|do|could) (?:i|we) (?:go to )?"
        r"(?:manage|edit|change|build|create|design|add|work on) (?:an? |our |my |the )?"
        r"(website|landing page|site|software|app|modules?|(?:learning|training|workspace|platform) modules?|courses?)",text)
    if question:
        subject=question[1]
        if subject in ("website","landing page","site"):
            name="web design tools"
        elif subject in ("software","app"):
            name="software tools"
        elif subject.startswith(("learning","training","course")):
            name="learning setup"
        elif subject.startswith(("workspace","platform")):
            name="platform editor"
        else:
            name="modules"
    if previous:
        name=re.sub(r"^(?:actually|what about|how about)[, ]+(?:the )?", "",name)
        if text in ('never mind','nevermind','cancel','none of those','start over'):
            return dict(workspace='sdc',read_only=True,matches=[],navigation=[],answer='Closed the destination list.')
        ordinal=re.fullmatch(r"(?:number )?(first|second|third|fourth|fifth|[1-5])(?: one)?",text)
        pick=office_conversation.PICK.fullmatch("the "+ordinal[1] if ordinal else text)
        if pick and not pick[2]:
            index=office_conversation.selection(pick[1],0 if len(previous)==1 else None,len(previous))
            if index is None or not 0<=index<len(previous):
                return render(request,previous,'Choose one of the listed destinations.')
            return render(request,[previous[index]])
        alias=re.sub(r'^(?:(?:actually|instead|what about|how about)[, ]+)?(?:the )?', '',name)
        for key in previous:
            if key in ALIAS and re.fullmatch(ALIAS[key],alias):
                return render(request,[key])
        if len(previous)==1 and re.fullmatch(r'(?:how (?:do|can) i|where (?:do|can) i) (?:edit|manage|change) (?:it|that|this)',text):
            follow={'courses':'setup','mine':'setup','atlas':'design','doors':'design','business':'editor'}
            if previous[0] in follow:
                name=follow[previous[0]]
                title,choices=GROUPS.get(name,(None,[name]))
                return render(request,choices,title)
    key=next((k for k,pattern in NAMES.items() if re.fullmatch(pattern,name)),None)
    if key:
        title,choices=GROUPS.get(key,(None,[key]))
        return render(request,choices,title)
