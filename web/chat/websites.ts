// Labels are for display. Only the domains are sent to Exa.
export const groups: Record<string, Record<string, string>> = {
	'Popular in CS': {
		'ieeexplore.ieee.org': 'IEEE Xplore', 'dl.acm.org': 'ACM Digital Library',
		'arxiv.org': 'arxiv.org', 'usenix.org': 'USENIX', 'iacr.org': 'IACR',
		'github.com': 'github.com', 'reddit.com': 'Reddit', 'stackoverflow.com': 'Stack Overflow'
	},
	'Papers and conferences': {
		'ieeexplore.ieee.org': 'IEEE Xplore', 'dl.acm.org': 'ACM Digital Library',
		'arxiv.org': 'arXiv', 'usenix.org': 'USENIX', 'dblp.org': 'DBLP',
		'openreview.net': 'OpenReview', 'semanticscholar.org': 'Semantic Scholar',
		'proceedings.mlr.press': 'PMLR', 'vldb.org': 'VLDB'
	},
	'Computer architecture': {
		'computer.org': 'IEEE Computer Society', 'sigarch.org': 'SIGARCH',
		'hotchips.org': 'Hot Chips',
		'gem5.org': 'gem5', 'riscv.org': 'RISC-V', 'developer.arm.com': 'Arm Developer',
		'chipsalliance.org': 'CHIPS Alliance'
	},
	'Systems and networking': {
		'kernel.org': 'Linux kernel', 'lwn.net': 'LWN', 'usenix.org': 'USENIX',
		'sigops.org': 'SIGOPS', 'rfc-editor.org': 'RFC Editor', 'ietf.org': 'IETF',
		'llvm.org': 'LLVM', 'qemu.org': 'QEMU', 'opencompute.org': 'Open Compute'
	},
	'Cryptography': {
		'iacr.org': 'IACR', 'eprint.iacr.org': 'Cryptology ePrint', 'csrc.nist.gov': 'NIST CSRC',
		'cryptography.io': 'Python cryptography', 'openssl.org': 'OpenSSL',
		'crypto.stackexchange.com': 'Cryptography Stack Exchange'
	},
	'Hardware and GPUs': {
		'docs.nvidia.com': 'NVIDIA Docs', 'developer.nvidia.com': 'NVIDIA Developer',
		'rocm.docs.amd.com': 'AMD ROCm', 'amd.com': 'AMD', 'intel.com': 'Intel',
		'developer.arm.com': 'Arm', 'riscv.org': 'RISC-V', 'openroad.readthedocs.io': 'OpenROAD',
		'verilator.org': 'Verilator'
	},
	'Code and community': {
		'github.com': 'GitHub', 'gitlab.com': 'GitLab', 'stackoverflow.com': 'Stack Overflow',
		'stackexchange.com': 'Stack Exchange', 'reddit.com': 'Reddit',
		'news.ycombinator.com': 'Hacker News', 'docs.python.org': 'Python Docs',
		'developer.mozilla.org': 'MDN'
	},
	'General and science': {
		'wikipedia.org': 'Wikipedia', 'nature.com': 'Nature', 'science.org': 'Science',
		'pubmed.ncbi.nlm.nih.gov': 'PubMed', 'nasa.gov': 'NASA', 'nist.gov': 'NIST'
	}
};
