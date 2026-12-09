"""OPS-TS-NAT-01: restrict direct UDP only for explicitly configured WANs."""
import pathlib,subprocess,json,sys,ipaddress,os
BASE=pathlib.Path('/etc/kini-network')
CHAIN='KINI_TS_NAT_BYPASS'
def run(*args,check=True):return subprocess.run(['/usr/sbin/iptables','-w','5',*args],check=check,capture_output=True)
def exists(*args):
 result=run(*args,check=False)
 if result.returncode not in (0,1):result.check_returncode()
 return result.returncode==0
def rollback():
 while exists('-C','OUTPUT','-p','udp','--sport','41641','-j',CHAIN):
  run('-D','OUTPUT','-p','udp','--sport','41641','-j',CHAIN)
 if exists('-S',CHAIN):run('-F',CHAIN);run('-X',CHAIN)
if __name__=='__main__':
 assert os.geteuid()==0
 assert len(sys.argv)==2 and sys.argv[1] in {'apply','rollback','check'}
 if sys.argv[1]=='rollback':rollback();print('restored_original_routing');sys.exit(0)
 config=json.loads((BASE/'tailscale-nat-bypass.json').read_text())
 addresses=[ipaddress.IPv4Address(a) for a in config['wan_ipv4']]
 assert 1<=len(addresses)<=8 and all(a.is_global for a in addresses)
 assert config['udp_source_port']==41641
 if sys.argv[1]=='check':
  print(json.dumps({'configuration':'valid','wan_targets':len(addresses)}));sys.exit(0)
 if not exists('-S',CHAIN):run('-N',CHAIN)
 try:
  for address in addresses:
   args=('-d',str(address)+'/32','-j','DROP')
   if not exists('-C',CHAIN,*args):run('-A',CHAIN,*args)
  if not exists('-C','OUTPUT','-p','udp','--sport','41641','-j',CHAIN):run('-I','OUTPUT','1','-p','udp','--sport','41641','-j',CHAIN)
 except Exception:rollback();raise
 print(json.dumps({'udp_direct_bypass':'active','wan_targets':len(addresses),'public_tcp_rules_changed':False}))
