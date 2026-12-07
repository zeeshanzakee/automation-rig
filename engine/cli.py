import argparse, json
from engine.foundation import ROOT, provision, discover

def main():
    p=argparse.ArgumentParser(prog='rig'); sub=p.add_subparsers(dest='cmd',required=True)
    x=sub.add_parser('create-project'); x.add_argument('slug'); x.add_argument('--name',required=True)
    sub.add_parser('projects'); sub.add_parser('vector-health'); sub.add_parser('catalogue')
    a=p.parse_args()
    if a.cmd=='create-project': print(provision(a.slug,a.name))
    elif a.cmd=='projects': print(json.dumps([m for _,m in discover()],indent=2))
    elif a.cmd=='vector-health':
        from engine.vector import health
        print(health())
    else:
        from engine.foundation import read
        for folder in ('agents','skills','tools'):
            print(folder,len(list((ROOT/folder).rglob('*.json'))),'design definitions; not activated')
if __name__=='__main__': main()
