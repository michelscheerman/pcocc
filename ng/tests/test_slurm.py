import pytest
import yaml

from pcocc.batch.base import ProcessType
from pcocc.batch.slurm import SlurmManager, expand_nodeset, parse_mem_per_core, parse_tasks_per_node
from pcocc.errors import BatchError, InvalidJobError
from pcocc.kvstore.memory import MemoryKeyStore


@pytest.mark.parametrize('spec, expected', [
    ('2(x3),1', [0, 0, 1, 1, 2, 2, 3]),
    ('4', [0, 0, 0, 0]),
    ('1,1', [0, 1]),
    ('3(x2)', [0, 0, 0, 1, 1, 1]),
])
def test_parse_tasks_per_node(spec, expected):
    assert parse_tasks_per_node(spec) == expected


@pytest.mark.parametrize('nodeset, expected', [
    ('node1', ['node1']),
    ('node[1-3]', ['node1', 'node2', 'node3']),
    ('node[1-3,5]', ['node1', 'node2', 'node3', 'node5']),
    ('node[01-03]', ['node01', 'node02', 'node03']),
    ('node[1-2],login0', ['node1', 'node2', 'login0']),
    ('a[1-2]-ib,b3', ['a1-ib', 'a2-ib', 'b3']),
])
def test_expand_nodeset(nodeset, expected):
    assert expand_nodeset(nodeset) == expected


def test_parse_mem_per_core():
    assert parse_mem_per_core('... MinMemoryCPU=2048M ...', 4) == 2048
    assert parse_mem_per_core('... MinMemoryCPU=2G ...', 4) == 2048
    assert parse_mem_per_core('... MinMemoryNode=8192M ...', 4) == 2048
    assert parse_mem_per_core('... MinMemoryNode=8G ...', 4) == 2048

    with pytest.raises(BatchError):
        parse_mem_per_core('no memory info', 4)


JOB_ENV = {
    'SLURM_JOB_ID': '1234',
    'SLURM_NODELIST': 'node[1-3]',
    'SLURM_TASKS_PER_NODE': '2(x2),1',
    'SLURM_PROCID': '3',
    'SLURM_CPUS_PER_TASK': '4',
}


@pytest.fixture
def store():
    return MemoryKeyStore()


async def setup_manager(store, fake_runner, proc_type=ProcessType.SETUP,
                        hostname='node1', env=JOB_ENV, **kwargs):
    return await SlurmManager.create(store, fake_runner, 'alice',
                                     proc_type=proc_type, env=env,
                                     hostname=hostname, **kwargs)


async def test_job_state_from_env(store, fake_runner):
    mgr = await setup_manager(store, fake_runner)

    assert mgr.batchid == 1234
    assert mgr.in_a_job
    assert mgr.nodeset == ['node1', 'node2', 'node3']
    assert mgr.node_rank == 0
    assert mgr.num_nodes == 3

    # Rank map from SLURM_TASKS_PER_NODE: 2 VMs on node1/node2, 1 on node3
    assert mgr.vm_count() == 5
    assert [mgr.get_host_rank(r) for r in range(5)] == [0, 0, 1, 1, 2]
    assert [mgr.get_rank_on_host(r) for r in range(5)] == [0, 1, 0, 1, 0]

    assert mgr.task_rank == 3
    assert mgr.num_cores == 4

    # The setup process on the first node published the rank map
    data = await store.get('/pcocc/cluster/1234/rank_map')
    assert yaml.safe_load(data.value) == [0, 0, 1, 1, 2]

    # No external commands were needed
    assert fake_runner.calls == []


async def test_rank_map_loaded_by_user_process(store, fake_runner):
    await setup_manager(store, fake_runner)

    user_mgr = await setup_manager(store, fake_runner,
                                   proc_type=ProcessType.USER,
                                   hostname='node2')
    assert user_mgr.node_rank == 1
    assert user_mgr.vm_count() == 5
    assert user_mgr.is_rank_local(2)
    assert not user_mgr.is_rank_local(0)


async def test_nodeset_from_squeue(store, fake_runner):
    # Targeting a job from outside its allocation queries squeue
    fake_runner.respond(['squeue', '-j', '99'], stdout='node[1-2]\n')

    await setup_manager(store, fake_runner, proc_type=ProcessType.SETUP,
                        env={'SLURM_TASKS_PER_NODE': '1(x2)'}, batchid=99)

    assert ['squeue', '-j', '99', '-u', 'alice', '-h', '-o', '%N'] \
        in fake_runner.calls


async def test_find_job_by_name(store, fake_runner):
    fake_runner.respond(['squeue', '-n', 'myjob'], stdout='4321\n')
    fake_runner.respond(['squeue', '-n', 'missing'], stdout='')
    fake_runner.respond(['squeue', '-n', 'dup'], stdout='1\n2\n')

    mgr = SlurmManager(store, fake_runner, 'alice')

    assert await mgr.find_job_by_name('alice', 'myjob') == 4321

    with pytest.raises(InvalidJobError, match='no valid match'):
        await mgr.find_job_by_name('alice', 'missing')

    with pytest.raises(InvalidJobError, match='ambiguous'):
        await mgr.find_job_by_name('alice', 'dup')


async def test_list_all_jobs(store, fake_runner):
    fake_runner.respond(['squeue', '-ho', '%A'], stdout='1\n2\n3\n')

    mgr = SlurmManager(store, fake_runner, 'alice')
    assert await mgr.list_all_jobs() == [1, 2, 3]


async def test_get_job_details(store, fake_runner):
    # Jobs 100 and 200 have pcocc state; only 100 is in the squeue output
    await store.put('/pcocc/cluster/100/rank_map', '[0]')
    await store.put('/pcocc/cluster/200/rank_map', '[0]')
    await store.put('/pcocc/cluster/users/alice/100/foo', 'x')

    fake_runner.respond(
        ['squeue'],
        stdout='100 alice 5:00 1:00:00 part 2 R pcocc\n'
               '300 bob 1:00 1:00:00 part 1 R other\n')

    mgr = SlurmManager(store, fake_runner, 'alice')
    details = await mgr.get_job_details()

    assert len(details) == 1
    assert details[0]['batchid'] == 100
    assert details[0]['user'] == 'alice'
    assert details[0]['node_count'] == 2
    assert details[0]['jobname'] == 'pcocc'


async def test_mem_per_core(store, fake_runner):
    fake_runner.respond(['scontrol', 'show', 'jobid=1234'],
                        stdout='JobId=1234 MinMemoryCPU=2048M ...')

    mgr = await setup_manager(store, fake_runner)
    assert await mgr.mem_per_core() == 2048
    assert ['scontrol', 'show', 'jobid=1234'] in fake_runner.calls


async def test_not_in_a_job(store, fake_runner):
    mgr = await SlurmManager.create(store, fake_runner, 'alice', env={})
    assert not mgr.in_a_job
    assert mgr.batchid == 0

    from pcocc.errors import NoJobError
    with pytest.raises(NoJobError):
        _ = mgr.task_rank


async def test_command_argv(store, fake_runner):
    mgr = SlurmManager(store, fake_runner, 'alice',
                       batch_args=['-p', 'special'])

    assert mgr.run_argv(['-n', '2'], 'mytpl:2', ['cmd']) == \
        ['srun', '-n', '2', '--vm', 'mytpl:2', 'cmd']
    assert mgr.alloc_argv(['-n', '2'], ['sh']) == \
        ['salloc', '-p', 'special', '-n', '2', 'sh']
    assert mgr.batch_argv(['-n', '2'], 'script.sh') == \
        ['sbatch', '-J', 'pcocc', '--signal', '15',
         '-p', 'special', '-n', '2', 'script.sh']
