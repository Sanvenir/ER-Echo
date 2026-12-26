-- Run with Lua 5.1 from the repository root.
TARGET_SELF, TARGET_HOSTPLAYER, TARGET_ENE_0, TARGET_NONE = -1, 82, 0, -2
ARM_R, ARM_L, WEP_Primary, WEP_Tertiary = 1, 0, 0, 2
AI_DIR_TYPE_CENTER, AI_SPA_DIR_TYPE_TargetF, POINT_AI_FIXED_POS = 0, 1, 2
GOAL_COMMON_Wait, GOAL_COMMON_AttackTunableSpin, GOAL_COMMON_ApproachTarget = 1, 2, 3
GOAL_COMMON_ToTargetWarp = 4
NPC_ATK_L1, NPC_ATK_R1, NPC_ATK_ArrowKeyLeft, NPC_ATK_Up_L1 = 4, 0, 16, 131
INTERUPT_ActivateSpecialEffect, INTERUPT_LoseSightTarget = 1, 2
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
