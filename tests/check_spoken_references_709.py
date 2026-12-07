"""Exhaustive generated formatting checks. Run with python tests/check_spoken_references_709.py."""
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.services.pds_spoken_reference import job_number

def check():
    count=0
    for month in range(1,13):
        for year in range(100):
            mm,yy=f'{month:02}',f'{year:02}'
            for seq in range(1,501):
                expected=f'{mm}{yy}-{seq}'
                digit_words=' '.join('zero one two three four five six seven eight nine'.split()[int(c)] for c in str(seq))
                for text in (expected, f'Job {mm} {yy}-{seq}.',f'Ticket #{mm}{yy} dash {digit_words}', f'use job number {mm} {yy}–{seq}'):
                    actual=job_number(text)
                    assert actual==expected,(text,actual,expected)
                    count+=1
    print(f'{count:,} generated job-number cases passed; 600,000 distinct ticket numbers.')

if __name__=="__main__":check()
