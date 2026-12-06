"""Synthetic V2 full padding regression; needs existing PyCryptodome only."""
import os,struct
from Crypto.Cipher import AES
from wxv2 import decrypt_v2,parse_layout,V2_SIG,V2FormatError
key=os.urandom(16);head=os.urandom(1024);middle=b'synthetic-middle';tail=b'synthetic-tail';xor=173
cipher=AES.new(key,AES.MODE_ECB).encrypt(head+bytes([16])*16)
data=V2_SIG+struct.pack('<II',1024,len(tail))+b'\1'+cipher+middle+bytes(x^xor for x in tail)
assert parse_layout(data).aes_ct_end==15+1040
assert decrypt_v2(data,key,xor)==head+middle+tail
for bad in (data[:14]+b'\2'+data[15:],data[:20],data[:-20]):
 try:parse_layout(bad)
 except V2FormatError:pass
 else:raise AssertionError('Malformed V2 accepted')
key=None
print('PASS: synthetic V2 AES +16 PKCS7 roundtrip and rejected layouts; no real keys/files')
