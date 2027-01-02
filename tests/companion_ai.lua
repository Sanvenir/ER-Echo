-- Run with Lua 5.1 from the repository root.
TARGET_SELF, TARGET_HOSTPLAYER, TARGET_ENE_0, TARGET_NONE = -1, 82, 0, -2
ARM_R, ARM_L, WEP_Primary, WEP_Tertiary = 1, 0, 0, 2
AI_DIR_TYPE_CENTER, AI_SPA_DIR_TYPE_TargetF, POINT_AI_FIXED_POS = 0, 1, 2
GOAL_COMMON_Wait, GOAL_COMMON_AttackTunableSpin, GOAL_COMMON_ApproachTarget = 1, 2, 3
GOAL_COMMON_ToTargetWarp, GOAL_COMMON_WaitWithAnime = 4, 5
NPC_ATK_L1, NPC_ATK_R1, NPC_ATK_ArrowKeyLeft, NPC_ATK_Up_L1 = 4, 0, 16, 131
NPC_ATK_Up = 18
INTERUPT_ActivateSpecialEffect, INTERUPT_LoseSightTarget = 1, 2
INTERUPT_Damaged, INTERUPT_FindEnemy = 3, 4
dofile("ai/096720_logic.lua")

local function helper(f, name)
    for i = 1, 60 do
        local key, fn = debug.getupvalue(f, i)
        if key == name then return fn end
    end
    error(name)
end
local plan = helper(erEcho96720_Interupt, "planWeaponChange")
local seek = helper(erEcho96720_Logic, "pursueUnseen")
local regroup = helper(erEcho96720_Logic, "regroup")
local attack = helper(erEcho96720_Logic, "weaponChange")
local support = helper(erEcho96720_Logic, "supportAction")
local ai = {flags={}, numbers={}, visible=false, path=false, timer=0, slot=1, spell=6010}
function ai:GetTeamType() return 47 end
function ai:GetStringIndexedNumber(key) return self.numbers[key] or 0 end
function ai:SetStringIndexedNumber(key, value) self.numbers[key]=value end
function ai:IsEventFlag(id) return self.flags[id] or false end
function ai:SetEventFlag(id, value) self.flags[id]=value end
function ai:IsBattleState() return not self.idle end
function ai:IsSearchLowState() return false end
function ai:IsSearchHighState() return false end
function ai:IsCautionState() return false end
function ai:IsMemoryState() return false end
function ai:IsSearchTarget() return not self.idle end
function ai:IsVisibleCurrTarget() return self.visible end
function ai:GetHp(target) return target == TARGET_ENE_0 and self.enemyHp or 100 end
function ai:IsLadderAct() return false end
function ai:IsAiJumping() return false end
function ai:GetTimer() return self.timer end
function ai:SetTimer(_, value) self.timer=value end
function ai:GetDist(target)
    if target == TARGET_HOSTPLAYER then return self.hostDistance or 2 end
    return self.enemyDistance or 10
end
function ai:GetDistY(target)
    assert(target == TARGET_HOSTPLAYER)
    return self.hostHeight or 0
end
function ai:GetDistAtoB(a, b)
    assert(a == TARGET_HOSTPLAYER and b == TARGET_ENE_0)
    return self.enemyFromHost or 6
end
function ai:AddObserveSpecialEffectAttribute() end
function ai:IsInterupt(id) return id == self.interrupt end
function ai:GetSpecialEffectActivateInterruptId(id) return id == (self.signal or 15502) end
function ai:HasSpecialEffectId(_, id) return self.effects and self.effects[id] or false end
function ai:Replaning() self.replanned=true end
function ai:ClearSubGoal() self.goal=nil end
function common10000_Logic(actor) actor.goal="native" end
local function pulse(event)
    ai.replanned=false
    ai.interrupt=event or INTERUPT_ActivateSpecialEffect
    local result=erEcho96720_Interupt(ai, ai)
    assert(result == ai.replanned)
    if result then erEcho96720_Logic(ai) end
    return result
end
function ai:CheckDoesExistPath() return self.path end
function ai:GetRandam_Int(low) return low end
function ai:GetRandam_Float(low) return low end
function ai:GetEquipWeaponIndex() return self.slot end
function ai:GetEquipWeaponId(_, arm, slot)
    return arm == ARM_L and slot == 1 and 34000000 or 110000
end
function ai:GetWeaponBehaviorVarID() return 3400 end
function ai:GetEquipMagicId(_, slot) return slot == 1 and self.spell or -1 end
function ai:GetMagicCategory() return 1 end
function ai:CanShootMagicByType(id) return id == 34000000 and not self.incompatible end
function ai:GetAIUsageParam() return 10000010 end
function ai:Mod(n, m) return n % m end
function ai:IsBothHandMode() return false end
function ai:GetWeaponBothHandState() return -1 end
function ai:ChangeEquipMagicByMagicParamId(id) self.selected=id end
function ai:SetAIFixedMoveTargetSpecifyAngle(_, angle, distance) self.move=distance end
function ai:AddTopGoal(goal, _, input, target)
    self.goal, self.input, self.target = goal, input, target
end

assert(not plan(ai, 0, true))
assert(seek(ai, 0) and ai.goal == GOAL_COMMON_Wait)
ai.hostDistance=17.5
ai.numbers.EchoWeaponPending=1
assert(regroup(ai, 0) and ai.goal == GOAL_COMMON_ApproachTarget and ai.input == TARGET_HOSTPLAYER)
assert(ai.numbers.EchoWeaponPending == 0 and ai.numbers.EchoSeekingSight == 0)
ai.hostDistance=5
assert(regroup(ai, 0))
ai.hostDistance=3
assert(not regroup(ai, 0))
-- A covered enemy must not bypass the normal follow threshold.
ai.hostDistance, ai.enemyFromHost, ai.path=5, 12, true
erEcho96720_Logic(ai)
assert(ai.goal == GOAL_COMMON_Wait)
assert(seek(ai, 4) and ai.input == TARGET_ENE_0) -- explicit focus still pursues
ai.hostDistance=12
assert(not regroup(ai, 1) and not regroup(ai, 2) and not regroup(ai, 4))
ai.visible=true
assert(not regroup(ai, 0))
ai.hostDistance, ai.enemyFromHost, ai.enemyDistance=17, 19, 2
erEcho96720_Logic(ai)
assert(ai.goal == "native")
ai.visible, ai.path=false, true
assert(pulse(INTERUPT_LoseSightTarget) and ai.input == TARGET_ENE_0)
for i=1,5 do erEcho96720_Logic(ai) end
assert(ai.input == TARGET_ENE_0 and not pulse() and not pulse())
ai.visible=true
erEcho96720_Logic(ai)
assert(ai.goal == "native")
ai.visible=false
assert(pulse() and ai.input == TARGET_ENE_0)
assert(not pulse() and pulse() and ai.input == TARGET_HOSTPLAYER)
-- A native goal preempted the follow. Retry without cancelling each pulse.
ai.goal, ai.visible="interrupted", true
assert(not pulse() and not pulse() and pulse())
assert(ai.goal == GOAL_COMMON_ApproachTarget and ai.input == TARGET_HOSTPLAYER)
ai.hostDistance=6
assert(regroup(ai, 0))
ai.hostDistance, ai.enemyFromHost, ai.enemyDistance=3, 25, 22
erEcho96720_Logic(ai)
assert(ai.goal == GOAL_COMMON_Wait)
ai.hostDistance, ai.enemyFromHost, ai.enemyDistance=23, 24, 1
assert(regroup(ai, 0))
ai.hostDistance=3
assert(not regroup(ai, 0))
ai.hostDistance, ai.enemyFromHost, ai.enemyDistance=12, 13, 1
assert(not regroup(ai, 0))
ai.enemyHp=0
assert(pulse() and ai.input == TARGET_HOSTPLAYER)
ai.hostDistance, ai.idle, ai.enemyHp=3, true, nil
erEcho96720_Logic(ai)
ai.hostDistance=7.1
assert(pulse() and ai.input == TARGET_HOSTPLAYER)
ai.signal=15452
ai.flags[6751]=true
assert(not pulse()) -- never warp in the menu
ai.flags[6751]=false
ai.flags[6772], ai.flags[6773]=true, true
assert(not pulse()) -- another actor owns the pickup
ai.flags[6772], ai.flags[6773]=false, false
assert(pulse() and ai.goal == GOAL_COMMON_ToTargetWarp and ai.input == TARGET_HOSTPLAYER)
erEcho96720_Logic(ai)
assert(ai.goal == GOAL_COMMON_ApproachTarget) -- one-shot
ai.hostDistance=3
erEcho96720_Logic(ai)
ai.idle, ai.hostDistance=false, 12
erEcho96720_Logic(ai)
assert(not pulse() and ai.goal == "native") -- stationary combatant
ai.signal=nil
-- A crowded outer ring can rejoin combat without pressing into the host.
ai.idle, ai.flags[6718], ai.hostDistance=true, true, 23
assert(regroup(ai, 0) and ai.target == 3)
ai.hostDistance=4.6
assert(regroup(ai, 0))
ai.hostDistance=3.87
assert(not regroup(ai, 0))
ai.flags[6719], ai.hostDistance=true, 8
assert(regroup(ai, 0) and ai.target == 3.5)
ai.hostDistance, ai.hostHeight=4.86, 4
assert(regroup(ai, 0) and ai.target == 2.5)
ai.idle, ai.hostHeight=false, 0
erEcho96720_Logic(ai)
assert(ai.goal == "native" and ai.numbers.EchoRegroup == 0)
ai.hostDistance=12
assert(not regroup(ai, 0)) -- in combat, below the normal 22 m leash
ai.signal=15452
assert(not pulse()) -- no warp for a stationary combatant in a large party
ai.signal, ai.flags[6734]=nil, true
erEcho96720_Logic(ai)
assert(ai.goal == GOAL_COMMON_ApproachTarget and ai.target == 3)
ai.hostDistance=2.9
erEcho96720_Logic(ai)
assert(ai.goal == GOAL_COMMON_Wait)
ai.flags[6734], ai.flags[6718], ai.flags[6719]=false, false, false
erEcho96720_Logic(ai)
ai.idle, ai.enemyDistance, ai.enemyFromHost=false, nil, nil
ai.hostDistance, ai.visible=2, false
assert(not regroup(ai, 0))
ai.path=true
assert(seek(ai, 0) and ai.goal == GOAL_COMMON_ApproachTarget)
ai.visible, ai.path, ai.timer = true, false, 0.5
assert(not plan(ai, 4, true)) -- fresh focus, stale visibility
assert(plan(ai, 0, false)) -- visible across a gap
ai.numbers.EchoWeaponPending, ai.visible = 1, false
assert(not attack(ai, 0) and not ai.selected) -- covered between plan and execution
ai.visible, ai.numbers.EchoWeaponTicks = true, 0
assert(plan(ai, 0, true))
ai.numbers.EchoWeaponPending=1
assert(attack(ai, 0) and ai.selected == 6010 and ai.target == TARGET_ENE_0)

local function heal(mode)
    ai.numbers.EchoHealPending=1
    ai.selected=nil
    return support(ai, mode or 0)
end
ai.flags[6759], ai.flags[6755], ai.spell = true, true, 6420
assert(not heal()) -- self only
ai.spell=6422
assert(not heal(2) and not heal(4))
ai.flags[6751]=true
assert(not heal())
ai.flags[6751], ai.flags[6800], ai.path = false, true, true
assert(heal() and ai.move == 3 and ai.goal == GOAL_COMMON_ApproachTarget and not ai.selected)
for flag = 6793, 6799 do ai.flags[flag]=true end
function ai:GetHpRate() return self.hostRatio end
ai.hostRatio=0.45
assert(heal() and ai.input == TARGET_HOSTPLAYER and not ai.selected)
ai.hostRatio=0.75
assert(not heal())
ai.flags[6800], ai.incompatible = false, true
assert(not heal())
ai.slot, ai.incompatible = 0, false
assert(heal() and ai.input == NPC_ATK_ArrowKeyLeft and not ai.flags[6754])
ai.slot=1
assert(heal() and ai.selected == 6422 and ai.input == NPC_ATK_L1)
assert(ai.target == TARGET_SELF and ai.flags[6754])
print("Passed combat, sight loss, follow retry, navigation, prayer, equipment and cast checks")

-- Two real Lua instances share exactly the same event flag table. The DLL
-- signals only the selected handle. A bystander receives its normal wakes.
local flags = {}
local function companion()
    local actor = setmetatable({
        flags=flags, numbers={}, effects={}, hostDistance=6, hostHeight=0,
        idle=true, interrupt=INTERUPT_ActivateSpecialEffect,
    }, {__index=ai})
    erEcho96720_Logic(actor)
    assert(actor.goal == "native")
    return actor
end
local function send(actor, id)
    actor.signal, actor.replanned = id, false
    actor.effects[id] = true
    local result = erEcho96720_Interupt(actor, actor)
    assert(result == actor.replanned)
    if result then erEcho96720_Logic(actor) end
    actor.effects[id] = nil
    return result
end
local one, two = companion(), companion()
two.effects[14723] = true
assert(send(two, 13720))
assert(two.goal == GOAL_COMMON_ApproachTarget and two.input == TARGET_HOSTPLAYER)
assert(two.target == 2 and two.numbers.EchoAgent == 1 and next(flags) == nil)
assert(not send(one, 15502) and one.goal == "native" and not one.numbers.EchoAgent)
assert(not send(two, 15502) and not send(two, 13720)) -- no navigation resets
erEcho96720_Logic(two)
assert(two.goal == GOAL_COMMON_ApproachTarget and two.input == TARGET_HOSTPLAYER)
two.effects[14723] = nil
assert(send(two, 13723) and two.goal == "native" and two.numbers.EchoAgent == 0)
assert(not send(two, 13720) and two.goal == "native") -- stale activation
assert(not send(one, 15502) and one.goal == "native")

-- Even simultaneous one-shots are independent of the player's shared bits.
flags[6740], flags[6742], flags[6744] = true, true, true -- ordinary sync bitmap
one.effects[14723], two.effects[14723] = true, true
assert(send(two, 13721) and two.goal == GOAL_COMMON_WaitWithAnime and two.input == 1022)
assert(one.goal == "native" and send(one, 13722) and one.input == 1060)
assert(not send(two, 13723)) -- late stop from the previous request
erEcho96720_Logic(two)
assert(two.goal == GOAL_COMMON_Wait) -- no second start
two.effects[14723] = nil
two.interrupt = INTERUPT_Damaged
assert(send(two, 15502) and two.goal == "native")
two.interrupt = INTERUPT_ActivateSpecialEffect
assert(one.input == 1060 and one.numbers.EchoAgent == -1)
one.effects[14723] = nil
assert(send(one, 13723) and one.goal == "native")
two.idle, two.effects[14723] = false, true
assert(not send(two, 13722) and two.goal == "native") -- fighting
two.idle, flags[6751] = true, true
assert(not send(two, 13721) and not send(two, 13720)) -- menu
flags[6751] = false
two.numbers.EchoOrder = 2 -- group order ended before this actor replanned
assert(send(two, 13720))
assert(two.numbers.EchoOrder == 0)
flags[6751] = true -- opening the gesture picker must preserve a live order
assert(not send(two, 15502))
erEcho96720_Logic(two)
assert(two.numbers.EchoAgent == 1 and two.goal == GOAL_COMMON_ApproachTarget)
flags[6734] = true -- player Beckon takes over before the stop arrives
assert(send(two, 15502) and two.numbers.EchoAgent == 0 and two.numbers.EchoOrder == 2)
assert(send(one, 15502) and one.numbers.EchoOrder == 2)
two.effects[14723] = nil
assert(not send(two, 13723) and two.numbers.EchoOrder == 2)
flags[6734], flags[6751] = false, false
assert(send(one, 15502) and send(two, 15502))
assert(one.goal == "native" and two.goal == "native")
-- The original mirror protocol still works on a non-agent actor.
flags[6742], flags[6741], flags[6743] = false, true, true
one.effects[14010] = true
assert(send(one, 15515) and one.goal == GOAL_COMMON_WaitWithAnime and one.input == 1026)
assert(two.goal == "native")
print("Passed per-actor recall, cancellation, gesture, damage and player override checks")

do
    local pointing, beckoning, witness = companion(), companion(), companion()
    pointing.effects[14723], beckoning.effects[14723] = true, true
    assert(send(pointing, 14610) and pointing.goal == GOAL_COMMON_WaitWithAnime and pointing.input == 1020)
    assert(send(beckoning, 14611) and beckoning.goal == GOAL_COMMON_WaitWithAnime and beckoning.input == 1023)
    assert(not flags[6733] and not flags[6734] and not flags[6806] and not flags[6735])
    assert(not send(witness, 15502) and witness.goal == "native")
    assert(not send(pointing, 14613) and pointing.input == 1020) -- stale rise
    erEcho96720_Logic(beckoning)
    assert(beckoning.goal == GOAL_COMMON_Wait)

    local resting = companion()
    resting.effects[14723] = true
    assert(send(resting, 14612) and resting.input == 1092)
    erEcho96720_Logic(resting)
    assert(resting.goal == GOAL_COMMON_Wait and not send(resting, 15502))
    assert(send(resting, 14613) and resting.input == NPC_ATK_Up)
    erEcho96720_Logic(resting)
    assert(resting.goal == GOAL_COMMON_Wait and resting.numbers.EchoAgent == -92)
    resting.effects[14723] = nil
    assert(send(resting, 13723) and resting.goal == "native")
    assert(send(resting, 14613) and resting.input == NPC_ATK_Up) -- cancelled during intro
    erEcho96720_Logic(resting)
    assert(resting.goal == "native" and not send(resting, 14612))

    -- Do not replay a pending celebration after the menu has closed.
    resting.effects[14723], resting.effects[13722], resting.signal = true, true, 13722
    assert(erEcho96720_Interupt(resting, resting))
    flags[6751] = true
    erEcho96720_Logic(resting)
    assert(resting.goal == "native" and resting.numbers.EchoAgent == 0)
    resting.effects[13722], flags[6751] = nil, false
    erEcho96720_Logic(resting)
    assert(resting.goal == "native")
    assert(send(resting, 14612))
    resting.idle = false
    assert(send(resting, 15502) and resting.numbers.EchoAgent == 0)
    resting.idle = true
    erEcho96720_Logic(resting)
    assert(resting.goal == "native")
    assert(send(resting, 14612))
    resting.effects[14723], resting.interrupt = nil, INTERUPT_Damaged
    assert(send(resting, 15502) and resting.goal == "native")
    resting.interrupt = INTERUPT_ActivateSpecialEffect
    assert(not send(resting, 14612))

    -- A real player order still wins, even before the local stop arrives.
    flags[6734] = true
    assert(send(pointing, 15502) and pointing.numbers.EchoOrder == 2)
    assert(send(beckoning, 15502) and beckoning.numbers.EchoOrder == 2)
    assert(send(witness, 15502) and witness.numbers.EchoOrder == 2)
    flags[6734] = false
    print("Passed actor-only Point/Beckon, Rest, stand-up, cancellation and interruption checks")
end

-- Move and wait packets are local to the recipient. A second actor can
-- receive different bits in the same frame, without any shared flag writes.
local left, right = companion(), companion()
local function packet(actor, payload, corrupt)
    local bits = payload + (1 + payload % 7) * 262144
    if corrupt then bits = bits + 1 end
    for bit = 0, 20 do
        local id = bit < 11 and 13753 + bit or 13810 + bit - 11
        actor.effects[id] = math.floor(bits / (2 ^ bit)) % 2 == 1
    end
end
local function point(self, target, angle, distance, ref)
    assert(target == TARGET_SELF and ref == AI_SPA_DIR_TYPE_TargetF)
    self.angle, self.reach = angle, distance
    self.sets = (self.sets or 0) + 1
end
left.SetAIFixedMoveTargetSpecifyAngle, right.SetAIFixedMoveTargetSpecifyAngle = point, point
left.path, right.path = true, true
left.effects[14723], right.effects[14723] = true, true
packet(left, 270 + 20 * 512)
packet(right, 90 + 15 * 512)
assert(send(right, 13752) and send(left, 13752))
assert(left.angle == -90 and left.reach == 4 and right.angle == 90 and right.reach == 3)
assert(left.goal == GOAL_COMMON_ApproachTarget and left.input == POINT_AI_FIXED_POS)
assert(not send(right, 15502) and not send(left, 15502))
erEcho96720_Logic(left)
assert(left.sets == 1 and right.sets == 1) -- no drifting point on replan
packet(right, 0)
assert(send(right, 13752) and right.goal == GOAL_COMMON_Wait)
assert(not send(right, 13752) and right.numbers.EchoAgent == 3)
packet(right, 10 * 512, true)
assert(not send(right, 13752) and right.sets == 1)
left.path = false
packet(left, 38 * 512)
assert(send(left, 13752) and left.goal == GOAL_COMMON_Wait)
assert(left.sets == 2 and left.angle == 0) -- no path, no fallback warp
left.idle, left.visible, left.hostDistance = false, true, 26
packet(left, 131072)
assert(send(left, 13752) and left.goal == "native")
assert(not send(left, 13752)) -- no combat replan on a renewed leash
packet(left, 0)
assert(send(left, 13752) and left.goal == GOAL_COMMON_Wait)
right.effects[14723] = nil
assert(send(right, 13723) and right.goal == "native")
assert(not send(right, 13752) and right.goal == "native")
flags[6734] = true
assert(send(left, 15502) and left.numbers.EchoAgent == 0 and left.numbers.EchoOrder == 2)
flags[6734] = false
print("Passed independent formation points, path refusal, combat leash, revocation and takeover checks")

do
    local walker = companion()
    walker.SetAIFixedMoveTargetSpecifyAngle = point
    walker.effects[14723], walker.path = true, true
    local refresh = 131072 + 25 * 512
    packet(walker, refresh)
    assert(not send(walker, 13752) and not walker.sets) -- cannot initiate movement
    packet(walker, 20 * 512)
    assert(send(walker, 13752) and walker.sets == 1)
    for angle = 1, 5 do
        packet(walker, refresh + angle)
        assert(not send(walker, 13752)) -- no ClearSubGoal, no replan
        assert(walker.goal == GOAL_COMMON_ApproachTarget and walker.angle == angle and walker.reach == 5)
        assert(walker.numbers.EchoPositionSteps == 0)
    end
    erEcho96720_Logic(walker)
    assert(walker.sets == 6 and walker.input == POINT_AI_FIXED_POS)
    packet(walker, refresh + 30, true)
    assert(not send(walker, 13752) and walker.sets == 6)
    packet(walker, 131072 + 5) -- empty step count is not a combat permission
    assert(not send(walker, 13752) and walker.numbers.EchoAgent == 2)
    packet(walker, 180 + 10 * 512)
    assert(send(walker, 13752) and walker.angle == 180 and walker.sets == 7)
    walker.path = false
    packet(walker, refresh)
    assert(send(walker, 13752) and walker.goal == GOAL_COMMON_Wait and walker.sets == 8)
    walker.effects[14723] = nil
    assert(send(walker, 13752) and walker.goal == "native" and walker.sets == 8)
    walker.path, walker.effects[14723] = true, true
    packet(walker, 20 * 512)
    assert(send(walker, 13752))
    walker.interrupt = INTERUPT_Damaged
    assert(send(walker, 13752) and walker.numbers.EchoAgent == 0)
    print("Passed uninterrupted formation updates, hard turns, invalid paths, damage and release")
end

local focused, other = companion(), companion()
focused.idle, focused.path, focused.visible = false, true, false
focused.hostDistance, focused.enemyDistance = 25, 17
assert(send(focused, 13710) and focused.goal == GOAL_COMMON_ApproachTarget and focused.input == TARGET_ENE_0)
assert(focused.numbers.EchoFocus == 1 and not other.numbers.EchoFocus)
assert(not send(focused, 13710) and not send(focused, 15502))
assert(focused.goal == GOAL_COMMON_ApproachTarget and focused.input == TARGET_ENE_0)
assert(not send(other, 13711) and other.goal == "native")
-- Losing the native target to an unrelated enemy should not redirect a chase.
focused.SetAIFixedMoveTargetSpecifyAngle = point
packet(focused, 30 + 60 * 512)
assert(send(focused, 13710) and focused.input == POINT_AI_FIXED_POS)
assert(focused.reach == 12 and focused.angle == 30)
erEcho96720_Logic(focused)
assert(focused.sets == 1)
packet(focused, 0)
assert(send(focused, 13710) and focused.input == TARGET_ENE_0)
assert(send(focused, 13711) and focused.numbers.EchoFocus == 0 and focused.input == TARGET_HOSTPLAYER)
focused.hostDistance, focused.idle = 3, true
assert(send(focused, 13710) and focused.goal == GOAL_COMMON_Wait)
focused.timer = 0
erEcho96720_Logic(focused)
assert(focused.goal == "native")
assert(send(focused, 13710))
flags[6734] = true
assert(send(focused, 15502) and focused.numbers.EchoFocus == 0 and focused.numbers.EchoOrder == 2)
flags[6734] = false
print("Passed focus renewal, independent release, timeout and player precedence checks")

local healer, other = companion(), companion()
healer.effects[14723], healer.slot, healer.spell = true, 0, 6422
packet(healer, 6422 * 16 + 1, true)
assert(not send(healer, 13712))
packet(healer, 0)
assert(send(healer, 13712) and healer.input == TARGET_HOSTPLAYER and healer.target == 0.9)
packet(healer, 6422 * 16 + 1)
assert(send(healer, 13712) and healer.input == NPC_ATK_ArrowKeyLeft and not flags[6810])
healer.slot = 1
assert(send(healer, 13712) and healer.input == NPC_ATK_L1 and flags[6810])
assert(healer.selected == 6422 and healer.target == TARGET_SELF and other.goal == "native")
erEcho96720_Logic(healer)
assert(healer.goal == GOAL_COMMON_Wait and not send(healer, 13712))
healer.effects[14723] = nil
assert(send(healer, 13723) and healer.numbers.EchoCasting == 0)
other.effects[14723], other.effects[13713], other.effects[13717] = true, true, true
other.slot, other.spell, other.idle, other.enemyHp = 1, 6010, false, 0
packet(other, 6010 * 16 + 1)
assert(send(other, 13712) and other.goal == GOAL_COMMON_Wait and not flags[6811])
other.enemyHp = 300
assert(send(other, 13712) and other.input == NPC_ATK_L1 and other.target == TARGET_ENE_0)
assert(flags[6811] and flags[6810])
flags[6734] = true
assert(send(other, 15502) and other.numbers.EchoCasting == 0 and other.numbers.EchoOrder == 2)
flags[6734], flags[6810] = false, false
local replace = companion()
replace.effects[14723] = true
packet(replace, 0)
assert(send(replace, 13712) and replace.numbers.EchoCasting == 1)
packet(replace, 20 * 512)
assert(send(replace, 13752) and replace.numbers.EchoCasting == 0)
assert(replace.numbers.EchoAgent == 2)
print("Passed rescue, equip, directed casting, single input and player override checks")

local owned, neighbour = companion(), companion()
owned.timers = {}
function owned:SetTimer(n, value) self.timers[n] = value end
function owned:GetTimer(n) return self.timers[n] or 0 end
owned.numbers.EchoRetaliating = 1
assert(send(owned, 13718) and owned.goal == GOAL_COMMON_Wait)
assert(owned.numbers.EchoRetaliating == 0 and neighbour.goal == "native")
owned.idle, owned.enemyHp, owned.hostDistance = false, 800, 18
for _, signal in ipairs({15502, 15458, 15459, 15452, 15513, 15514, 13718}) do
    assert(not send(owned, signal))
    erEcho96720_Logic(owned)
    assert(owned.goal == GOAL_COMMON_Wait)
end
owned.effects[14723] = true
assert(send(owned, 13720) and owned.goal == GOAL_COMMON_ApproachTarget)
assert(not send(owned, 13718) and owned.goal == GOAL_COMMON_ApproachTarget)
owned.effects[14723] = nil
assert(send(owned, 13723) and owned.goal == GOAL_COMMON_Wait)
owned.idle, owned.hostDistance = true, 2
assert(send(owned, 13719) and owned.goal == "native")
assert(send(owned, 13718))
owned.timers[13] = 0
erEcho96720_Logic(owned)
assert(owned.goal == "native")
print("Passed exclusive wait, native wake suppression, directed movement, release and lease expiry")

local defender = companion()
function defender:GetExcelParam() return "battle" end
assert(send(defender, 13703) and defender.goal == GOAL_COMMON_Wait)
defender.visible, defender.enemyHp, defender.enemyDistance = true, 100, 4
erEcho96720_Logic(defender)
assert(defender.goal == GOAL_COMMON_Wait) -- a nearby neutral alone is insufficient
defender.idle = false
erEcho96720_Logic(defender)
assert(defender.goal == "battle")
assert(not send(defender, 13703) and defender.goal == "battle")
defender.visible = false
assert(send(defender, 13703) and defender.goal == GOAL_COMMON_Wait)
defender.visible, defender.enemyDistance, defender.enemyFromHost = true, 20, 28
erEcho96720_Logic(defender)
assert(defender.goal == GOAL_COMMON_Wait)
defender.enemyDistance = 3
erEcho96720_Logic(defender)
assert(defender.goal == "battle")
assert(send(defender, 13718) and defender.goal == GOAL_COMMON_Wait)
defender.effects[14723] = true
assert(send(defender, 13720) and defender.goal == GOAL_COMMON_ApproachTarget)
assert(not send(defender, 13703))
erEcho96720_Logic(defender)
assert(defender.goal == GOAL_COMMON_ApproachTarget)
defender.effects[14723] = nil
assert(send(defender, 13723) and defender.goal == "battle")
assert(send(defender, 13718) and defender.goal == GOAL_COMMON_Wait)
print("Passed native battle on contact, loss of sight, leash, cease and player recall precedence")

for _, state in ipairs({"first", "idle", "fighting", "strict", "release"}) do
    local a = companion()
    function a:GetExcelParam() return "battle" end
    if state ~= "first" then
        assert(send(a, state == "strict" and 13718 or 13703))
    end
    if state == "fighting" then
        a.visible, a.enemyHp, a.enemyDistance, a.idle = true, 100, 3, false
        erEcho96720_Logic(a)
        assert(a.goal == "battle")
    end
    a.effects[14723], a.effects[13720] = true, true
    function a:GetSpecialEffectActivateInterruptId(id) return id == self.signal or id == 13720 end
    assert(send(a, state == "release" and 13719 or 13718))
    if state == "release" then
        assert(a.goal == "native" and a.numbers.EchoAgent == 0)
    else
        assert(a.goal == GOAL_COMMON_ApproachTarget and a.numbers.EchoAgent == 1)
        assert(not send(a, 13718)) -- no repeated reset during navigation
    end
end
print("Passed same-frame ownership and recall during initial takeover, idle, battle, renewal and release")
