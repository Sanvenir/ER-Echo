-- ER Echo companion logic 96720. The DLL sets these transient bits before
-- waking the active goal. String-indexed numbers belong to each AI instance.
local function order(ai)
    if ai:GetTeamType(TARGET_SELF) ~= 47 then return 0 end
    if ai:IsEventFlag(6734) then return 2 end
    if ai:IsEventFlag(6806) then
        if ai:IsEventFlag(6735) then return 5 end
        return 4
    end
    if ai:IsEventFlag(6733) then
        if ai:IsEventFlag(6735) then return 3 end
        return 1
    end
    return 0
end

local function peaceful(ai)
    return not ai:IsBattleState() and not ai:IsSearchLowState()
        and not ai:IsSearchHighState() and not ai:IsCautionState()
        and not ai:IsMemoryState()
end

local function canGesture(ai)
    return not ai:IsBattleState() or ai:GetHp(TARGET_HOSTPLAYER) <= 0
end

local function lootTicket(ai)
    if ai:IsEventFlag(6792) then return 2 end
    return 1
end

local function ownsLoot(ai)
    return ai:IsEventFlag(6772) and ai:GetStringIndexedNumber("EchoLootTicket") == lootTicket(ai)
end

local function canLoot(ai, mode)
    return mode == 0 and ai:GetTeamType(TARGET_SELF) == 47
        and peaceful(ai) and not ai:IsEventFlag(6751)
        and ai:GetHp(TARGET_HOSTPLAYER) > 0
        and not ai:IsLadderAct(TARGET_SELF) and not ai:IsAiJumping()
        and ai:GetStringIndexedNumber("EchoRetaliating") == 0
        and ai:GetStringIndexedNumber("EchoGestureHolding") == 0
        and ai:GetStringIndexedNumber("EchoGestureInput") == 0
end

local function readFlagNumber(ai, first, width)
    local number = 0
    for bit = 0, width - 1 do
        if ai:IsEventFlag(first + bit) then number = number + 2 ^ bit end
    end
    return number
end

-- Elden Ring exposes timer slots 0-15. The common AI uses 14 and 15
-- for damage and replanning. Slots 12 and 13 are used for mounts.
local IDLE_TIMER = 12
local RETALIATION_TIMER = 13

local function canWander(ai)
    return ai:GetTeamType(TARGET_SELF) == 47 and ai:IsEventFlag(6752)
        and not ai:IsEventFlag(6751) and ai:GetHp(TARGET_HOSTPLAYER) > 0
        and not ai:IsLadderAct(TARGET_SELF) and not ai:IsLadderAct(TARGET_HOSTPLAYER)
        and not ai:IsAiJumping() and peaceful(ai) and ai:GetDist(TARGET_HOSTPLAYER) <= 6
end

local function randomDelay(ai, low, high)
    ai:SetTimer(IDLE_TIMER, ai:GetRandam_Float(low, high))
end

local function hasWeapon(ai, hand, slot)
    local weapon = ai:GetEquipWeaponId(TARGET_SELF, hand, slot)
    return weapon > 0 and weapon ~= 110000 -- empty hand
end

local function hasWeaponPair(ai, hand)
    return hasWeapon(ai, hand, WEP_Primary) and hasWeapon(ai, hand, WEP_Secondary)
end

-- The native NPC AI usage parameter encodes offensive spell type and preferred distance.
local function attackSpellRange(ai, spell)
    local usage = ai:GetAIUsageParam(0, spell)
    local kind = math.floor(usage / 1000000)
    if kind < 10 or kind > 12 then return 0 end
    local distance = ai:Mod(usage, 100)
    if distance == 10 then return 20 end
    if distance == 20 then return 7.5 end
    if distance == 21 then return 3.5 end
    if distance == 30 then return 1.5 end
    if kind == 10 then return 10 end
    if kind == 11 then return 6 end
    return 2.5
end

local function bowInput(ai, behavior)
    local ammo, family = ARROW_OR_BOLT_Arrow, 50
    if behavior >= 4400 then ammo, family = ARROW_OR_BOLT_Bolt, 53
    elseif behavior >= 4300 then ammo, family = ARROW_OR_BOLT_Bolt, 52
    elseif behavior >= 4200 then family = 51 end
    for slot = 0, 1 do
        local id = ai:GetEquipArrowBoltId(TARGET_SELF, ammo, slot)
        if id > 0 and math.floor(ai:GetWeaponBehaviorVarID(id) / 100) == family then
            if slot == 0 then return NPC_ATK_R1Hold end
            return NPC_ATK_R2Hold
        end
    end
end

local function combatTarget(ai, mode)
    if ai:GetTeamType(TARGET_SELF) ~= 47 or mode == 2
        or not ai:IsSearchTarget(TARGET_ENE_0) or ai:GetHp(TARGET_ENE_0) <= 0
        or ai:IsEventFlag(6751) or ai:IsLadderAct(TARGET_SELF) or ai:IsAiJumping()
        or ai:GetStringIndexedNumber("EchoRetaliating") == 1 then return false end
    if mode == 1 or mode == 3 then
        local reach = ai:GetStringIndexedNumber("EchoReach")
        local offset = ai:GetDistAtoB(TARGET_ENE_0, POINT_AI_FIXED_POS)
        return reach > 2 and offset >= 0 and offset <= reach
    end
    return mode ~= 0 or ai:IsBattleState()
end

-- Navigability and visibility are independent (a cliff vs. a closed door).
-- The search target can persist after the enemy has disappeared behind cover.
local function behindCover(ai, mode)
    return combatTarget(ai, mode) and not ai:IsVisibleCurrTarget()
end

-- ForceEnemy initially reports a visible target even across floors. While
-- following a focus order the idle timer is free for the first sight update.
local function acquiringFocus(ai, mode)
    return (mode == 4 or mode == 5) and ai:GetTimer(IDLE_TIMER) > 0
end

local FOLLOW_DISTANCE = 7
local HOME_DISTANCE = 3.5
local BATTLE_DISTANCE = 22 -- just inside the native buddy follow limit (23)

-- The DLL counts living companions for both normal follow and Beckon.
-- Keep the original height tolerance when the party is on different floors.
local function extraSpace(ai)
    if not ai:IsEventFlag(6718) or ai:GetDistY(TARGET_HOSTPLAYER) > HOME_DISTANCE then
        return 0
    end
    if ai:IsEventFlag(6719) then return 2 end
    return 1
end

-- Don't run straight back out after regrouping to chase the same remote
-- target. Keep fighting if the buddy is already in close contact.
local function remoteEnemy(ai)
    return ai:GetDist(TARGET_ENE_0) > 6
        and ai:GetDistAtoB(TARGET_HOSTPLAYER, TARGET_ENE_0) > BATTLE_DISTANCE
end

-- Count the DLL's 30-frame pulses, not replans. A turn, dodge or another
-- actor crossing the line of sight must not immediately cancel a fight.
local function trackFight(ai, mode, wake)
    if mode ~= 0 or ai:GetStringIndexedNumber("EchoRegroup") ~= 0
        or ai:GetStringIndexedNumber("EchoRetaliating") ~= 0 then
        ai:SetStringIndexedNumber("EchoSightTicks", 0)
    elseif combatTarget(ai, mode) and ai:IsVisibleCurrTarget() and not remoteEnemy(ai) then
        ai:SetStringIndexedNumber("EchoSightTicks", 3)
    else
        local ticks = ai:GetStringIndexedNumber("EchoSightTicks")
        if ticks > 0 then
            if ai:IsSearchTarget(TARGET_ENE_0) and ai:GetHp(TARGET_ENE_0) <= 0 then
                ai:SetStringIndexedNumber("EchoSightTicks", 0)
            elseif wake then
                ai:SetStringIndexedNumber("EchoSightTicks", ticks - 1)
            end
        end
    end
end

local function needsRegroup(ai, mode)
    if ai:GetStringIndexedNumber("EchoAgent") == 4 then return false end
    if mode ~= 0 or ai:GetTeamType(TARGET_SELF) ~= 47 or ai:IsEventFlag(6751)
        or ai:GetHp(TARGET_HOSTPLAYER) <= 0 or ai:IsLadderAct(TARGET_SELF)
        or ai:IsAiJumping() or ai:GetStringIndexedNumber("EchoRetaliating") == 1
        or ai:GetStringIndexedNumber("EchoGestureHolding") == 1
        or ai:GetStringIndexedNumber("EchoGestureInput") ~= 0 then return false end
    local distance = ai:GetDist(TARGET_HOSTPLAYER)
    if distance <= HOME_DISTANCE + extraSpace(ai) then return false end
    if ai:GetStringIndexedNumber("EchoRegroup") ~= 0 then return true end
    if distance > BATTLE_DISTANCE then return true end
    return distance > FOLLOW_DISTANCE and ai:GetStringIndexedNumber("EchoSightTicks") == 0
end

local function regroup(ai, mode)
    trackFight(ai, mode, false)
    local stalled = ai:GetStringIndexedNumber("EchoFollowStalled") == 1
    ai:SetStringIndexedNumber("EchoFollowStalled", 0)
    if not needsRegroup(ai, mode) then
        ai:SetStringIndexedNumber("EchoRegroup", 0)
        return false
    end
    -- A one-second goal normally renews itself. Retry after three pulses
    -- if another native goal took over without calling Logic again.
    ai:SetStringIndexedNumber("EchoRegroup", 3)
    ai:SetStringIndexedNumber("EchoSightTicks", 0)
    ai:SetStringIndexedNumber("EchoSeekingSight", 0)
    ai:SetStringIndexedNumber("EchoWeaponPending", 0)
    ai:SetStringIndexedNumber("EchoWeaponAttempts", 0)
    ai:SetStringIndexedNumber("EchoRandomActive", 0)
    if stalled and ai:GetDist(TARGET_HOSTPLAYER) > FOLLOW_DISTANCE
        and not ai:IsLadderAct(TARGET_HOSTPLAYER) then
        ai:AddTopGoal(GOAL_COMMON_ToTargetWarp, 2, TARGET_HOSTPLAYER, AI_DIR_TYPE_B, 1.5, TARGET_HOSTPLAYER)
    else
        local stop = 2.5 + 0.5 * extraSpace(ai)
        ai:AddTopGoal(GOAL_COMMON_ApproachTarget, 1, TARGET_HOSTPLAYER, stop, TARGET_SELF, false, -1)
    end
    return true
end

local function pursueUnseen(ai, mode)
    if not behindCover(ai, mode) then
        ai:SetStringIndexedNumber("EchoSeekingSight", 0)
        return false
    end
    ai:SetStringIndexedNumber("EchoWeaponPending", 0)
    ai:SetStringIndexedNumber("EchoSeekingSight", 1)
    -- Only regroup() can send an unordered actor back. After sight expires
    -- don't chase a remembered position away from the host again.
    local nearby = mode == 0 and ai:GetDistAtoB(TARGET_HOSTPLAYER, TARGET_ENE_0) or -1
    if (mode ~= 0 or ai:GetStringIndexedNumber("EchoSightTicks") > 0
            or (nearby >= 0 and nearby <= FOLLOW_DISTANCE))
        and ai:CheckDoesExistPath(TARGET_ENE_0, AI_DIR_TYPE_CENTER, 0) then
        ai:AddTopGoal(GOAL_COMMON_ApproachTarget, 0.8, TARGET_ENE_0, 0.5, TARGET_SELF, false, -1)
    else
        ai:AddTopGoal(GOAL_COMMON_Wait, 0.4, TARGET_NONE)
    end
    return true
end

local function tacticalChoice(ai, caster, blocked, dist)
    local closeMelee = caster and not blocked and dist <= 3 and ai:GetRandam_Int(1, 100) <= 25
    local best, bestScore = nil, 0
    for _, hand in ipairs({ARM_R, ARM_L}) do
        for slot = WEP_Primary, WEP_Tertiary do
            local id = ai:GetEquipWeaponId(TARGET_SELF, hand, slot)
            if id > 0 and id ~= 110000 then
                local behavior = ai:GetWeaponBehaviorVarID(id)
                local score, spell, range, input, bow = 0, 0, 0, nil, false
                local crossbow = behavior >= 4300 and behavior < 4400
                if behavior >= 4000 and behavior < 4450 then
                    input = bowInput(ai, behavior)
                    if input then score, range, bow = 50, 35, true end
                else
                    -- Check the game's compatibility flag even for hybrid melee catalysts.
                    for memory = 0, 13 do
                        local magic = ai:GetEquipMagicId(TARGET_SELF, memory)
                        if magic > 0 and ai:CanShootMagicByType(id, ai:GetMagicCategory(magic)) then
                            local r = attackSpellRange(ai, magic)
                            if r > range and (dist <= 3 or r > 3.5) then
                                range, spell = r, magic
                            end
                        end
                    end
                    if spell > 0 then
                        score = 60 + range
                        input = hand == ARM_L and NPC_ATK_Up_L1 or NPC_ATK_Up_R1
                    elseif closeMelee and behavior > 0 and behavior < 3000 then
                        score, range = 100, 3
                        input = hand == ARM_L and NPC_ATK_L1 or NPC_ATK_R1
                    end
                end
                if blocked and dist > range * 1.5 then score = 0 end
                if score > 0 and ai:GetEquipWeaponIndex(hand) == slot then score = score + 1 end
                if score > bestScore then
                    bestScore = score
                    best = {hand=hand, slot=slot, spell=spell, range=range, input=input, bow=bow, crossbow=crossbow}
                end
            end
        end
    end
    return best
end

local function planWeaponChange(ai, mode, caster)
    ai:SetStringIndexedNumber("EchoCrossbowPress", -1)
    if acquiringFocus(ai, mode) or not combatTarget(ai, mode) or not ai:IsVisibleCurrTarget() then
        ai:SetStringIndexedNumber("EchoWeaponTicks", 0)
        ai:SetStringIndexedNumber("EchoWeaponAttempts", 0)
        return false
    end
    local ticks = ai:GetStringIndexedNumber("EchoWeaponTicks")
    local attempts = ai:GetStringIndexedNumber("EchoWeaponAttempts")
    if ticks > 0 and attempts == 0 then
        ai:SetStringIndexedNumber("EchoWeaponTicks", ticks - 1)
        return false
    end
    local blocked = not ai:CheckDoesExistPath(TARGET_ENE_0, AI_DIR_TYPE_CENTER, 0)
    if caster or blocked then
        ai:SetStringIndexedNumber("EchoWeaponAttempts", 0)
        local dist = ai:GetDist(TARGET_ENE_0)
        local pick = tacticalChoice(ai, caster, blocked, dist)
        ai:SetStringIndexedNumber("EchoWeaponTicks", 2)
        if not pick then return false end
        local hand = pick.hand
        local input = pick.input
        local spell, approach = 0, 0
        local both = ai:GetWeaponBothHandState(TARGET_SELF)
        if ai:GetEquipWeaponIndex(hand) ~= pick.slot then
            input = hand == ARM_L and NPC_ATK_ArrowKeyLeft or NPC_ATK_ArrowKeyRight
            ai:SetStringIndexedNumber("EchoWeaponTicks", 1)
        elseif both ~= hand and ((pick.bow and not pick.crossbow) or ai:IsBothHandMode(TARGET_SELF)) then
            input = hand == ARM_L and NPC_ATK_ChangeStyleL or NPC_ATK_ChangeStyleR
        elseif not blocked and dist > pick.range + 2 then
            approach = pick.range
        else
            spell = pick.spell
            if pick.crossbow then
                -- GeneralNPC_Act11/12 and 51/52 queue two inputs for the same bolt slot.
                local secondary = input == NPC_ATK_R2Hold
                local press = secondary and NPC_ATK_R2 or NPC_ATK_R1
                if hand == ARM_L then
                    if both ~= ARM_L then press = secondary and NPC_ATK_L2 or NPC_ATK_L1 end
                    input = press
                end
                ai:SetStringIndexedNumber("EchoCrossbowPress", press)
            elseif both == ARM_L and not pick.bow then
                input = spell > 0 and NPC_ATK_Up_R1 or NPC_ATK_R1
            end
            ai:SetStringIndexedNumber("EchoWeaponTicks", ai:GetRandam_Int(4, 7))
        end
        ai:SetStringIndexedNumber("EchoCombatInput", input)
        ai:SetStringIndexedNumber("EchoCombatSpell", spell)
        ai:SetStringIndexedNumber("EchoCombatApproach", approach)
        return true
    end
    if mode ~= 0 and ai:GetStringIndexedNumber("EchoEngaged") == 0 then return false end
    local hand, slot
    if attempts > 0 then
        hand = ai:GetStringIndexedNumber("EchoWeaponHand")
        slot = ai:GetStringIndexedNumber("EchoWeaponSlot")
        if ai:GetEquipWeaponIndex(hand) == slot or not hasWeaponPair(ai, hand) then
            ai:SetStringIndexedNumber("EchoWeaponAttempts", 0)
            return false
        end
        ai:SetStringIndexedNumber("EchoWeaponAttempts", attempts - 1)
    else
        ai:SetStringIndexedNumber("EchoWeaponTicks", ai:GetRandam_Int(6, 14))
        local left = hasWeaponPair(ai, ARM_L)
        local right = hasWeaponPair(ai, ARM_R)
        if not left and not right then return false end
        hand = ARM_R
        if left and (not right or ai:GetRandam_Int(0, 1) == 0) then hand = ARM_L end
        slot = ai:GetRandam_Int(WEP_Primary, WEP_Secondary)
        if ai:GetEquipWeaponIndex(hand) == slot then return false end
        ai:SetStringIndexedNumber("EchoWeaponHand", hand)
        ai:SetStringIndexedNumber("EchoWeaponSlot", slot)
        ai:SetStringIndexedNumber("EchoWeaponAttempts", 2)
    end
    local behavior = ai:GetWeaponBehaviorVarID(ai:GetEquipWeaponId(TARGET_SELF, hand, slot))
    if behavior >= 4300 and behavior < 4400 and not bowInput(ai, behavior) then
        ai:SetStringIndexedNumber("EchoWeaponAttempts", 0)
        return false
    end
    local input = hand == ARM_L and NPC_ATK_ArrowKeyLeft or NPC_ATK_ArrowKeyRight
    ai:SetStringIndexedNumber("EchoCombatInput", input)
    ai:SetStringIndexedNumber("EchoCombatSpell", 0)
    ai:SetStringIndexedNumber("EchoCombatApproach", 0)
    return true
end

local function weaponChange(ai, mode)
    if ai:GetStringIndexedNumber("EchoWeaponPending") == 0 then return false end
    ai:SetStringIndexedNumber("EchoWeaponPending", 0)
    if not combatTarget(ai, mode) or not ai:IsVisibleCurrTarget() then return false end
    local approach = ai:GetStringIndexedNumber("EchoCombatApproach")
    if approach > 0 then
        if mode == 0 and remoteEnemy(ai) then return false end
        ai:AddTopGoal(GOAL_COMMON_ApproachTarget, 1.5, TARGET_ENE_0, approach, TARGET_ENE_0, false, -1)
    else
        local spell = ai:GetStringIndexedNumber("EchoCombatSpell")
        if spell > 0 then ai:ChangeEquipMagicByMagicParamId(spell) end
        local input = ai:GetStringIndexedNumber("EchoCombatInput")
        local press = ai:GetStringIndexedNumber("EchoCrossbowPress")
        if press >= 0 then
            ai:AddTopGoal(GOAL_COMMON_AttackTunableSpin, 2, press, TARGET_ENE_0, 999, 0, 0)
            ai:AddTopGoal(GOAL_COMMON_AttackTunableSpin, 2, input, TARGET_ENE_0, 999, 0, 0)
        else
            ai:AddTopGoal(GOAL_COMMON_AttackTunableSpin, 1.5, input, TARGET_ENE_0, 999, 0, 90)
        end
    end
    return true
end

-- The DLL selects one actor and one memorized prayer per pulse. Each step
-- (move, equip, cast) needs a fresh check of the patient's HP and position.
local function canSupport(ai, mode)
    return mode == 0 and ai:GetTeamType(TARGET_SELF) == 47
        and ai:IsEventFlag(6759) and not ai:IsEventFlag(6751)
        and ai:GetHp(TARGET_HOSTPLAYER) > 0 and not ownsLoot(ai)
        and not ai:IsLadderAct(TARGET_SELF) and not ai:IsAiJumping()
        and ai:GetStringIndexedNumber("EchoRetaliating") == 0
        and ai:GetStringIndexedNumber("EchoGestureHolding") == 0
        and ai:GetStringIndexedNumber("EchoGestureInput") == 0
end

local function equipSpell(ai, spell)
    local hand, slot
    for _, arm in ipairs({ARM_R, ARM_L}) do
        for index = WEP_Primary, WEP_Tertiary do
            local id = ai:GetEquipWeaponId(TARGET_SELF, arm, index)
            if id > 0 and id ~= 110000 and ai:CanShootMagicByType(id, ai:GetMagicCategory(spell)) then
                if not hand or ai:GetEquipWeaponIndex(arm) == index then
                    hand, slot = arm, index
                end
            end
        end
    end
    if not hand then return false end
    -- Select before switching hands so the previous memory isn't cast while
    -- the catalyst is coming out.
    ai:ChangeEquipMagicByMagicParamId(spell)
    local input
    if ai:GetEquipWeaponIndex(hand) ~= slot then
        input = hand == ARM_L and NPC_ATK_ArrowKeyLeft or NPC_ATK_ArrowKeyRight
    elseif ai:IsBothHandMode(TARGET_SELF) and ai:GetWeaponBothHandState(TARGET_SELF) ~= hand then
        input = hand == ARM_L and NPC_ATK_ChangeStyleL or NPC_ATK_ChangeStyleR
    else
        input = hand == ARM_L and not ai:IsBothHandMode(TARGET_SELF) and NPC_ATK_L1 or NPC_ATK_R1
        ai:AddTopGoal(GOAL_COMMON_Wait, 0.25, TARGET_SELF)
        return input, true
    end
    return input, false
end

local function supportAction(ai, mode)
    if ai:GetStringIndexedNumber("EchoHealPending") == 0 then return false end
    ai:SetStringIndexedNumber("EchoHealPending", 0)
    if not canSupport(ai, mode) then return false end
    local spell = ai:GetEquipMagicId(TARGET_SELF, readFlagNumber(ai, 6755, 4))
    if not ((spell >= 6421 and spell <= 6424) or spell == 6430 or spell == 6431
        or spell == 2006670) then return false end
    local step = readFlagNumber(ai, 6800, 2)
    if step > 0 then
        local heading = readFlagNumber(ai, 6793, 7)
        if heading == 127 then
            if ai:GetHpRate(TARGET_HOSTPLAYER) > 0.60 then return false end
            ai:AddTopGoal(GOAL_COMMON_ApproachTarget, 1, TARGET_HOSTPLAYER, 2, TARGET_SELF, false, -1)
            return true
        end
        local angle = heading * 360 / 127 - 180
        ai:SetAIFixedMoveTargetSpecifyAngle(TARGET_SELF, angle, step * 3, AI_SPA_DIR_TYPE_TargetF)
        if not ai:CheckDoesExistPath(POINT_AI_FIXED_POS, AI_DIR_TYPE_CENTER, 0) then return false end
        ai:AddTopGoal(GOAL_COMMON_ApproachTarget, 0.9, POINT_AI_FIXED_POS, 0.7, TARGET_SELF, false, -1)
        return true
    end
    local input, ready = equipSpell(ai, spell)
    if not input then return false end
    if ready then
        ai:SetEventFlag(6754, true)
        ai:SetStringIndexedNumber("EchoWeaponTicks", 7)
        ai:SetStringIndexedNumber("EchoWeaponAttempts", 0)
        randomDelay(ai, 6, 12)
    end
    ai:AddTopGoal(GOAL_COMMON_AttackTunableSpin, 3, input, TARGET_SELF, 999, 0, 0)
    return true
end

local function retaliationAttack(ai)
    local hand = ARM_R
    if ai:GetWeaponBothHandState(TARGET_SELF) == ARM_L then hand = ARM_L end
    local weapon = ai:GetCurrentEquipWeaponId(TARGET_SELF, hand)
    local behavior = ai:GetWeaponBehaviorVarID(weapon)
    if behavior >= 3300 and behavior < 3700 then
        for slot = 0, 13 do
            local spell = ai:GetEquipMagicId(TARGET_SELF, slot)
            if spell > 0 and ai:CanShootMagicByType(weapon, ai:GetMagicCategory(spell)) then
                ai:ChangeEquipMagicByMagicParamId(spell)
                ai:AddTopGoal(GOAL_COMMON_AttackTunableSpin, 1, NPC_ATK_R1, TARGET_HOSTPLAYER, 999, 0, 0)
                return
            end
        end
        ai:AddTopGoal(GOAL_COMMON_Wait, 0.3, TARGET_NONE)
        return
    end
    ai:AddTopGoal(GOAL_COMMON_AttackTunableSpin, 1, NPC_ATK_R1, TARGET_HOSTPLAYER, 999, 0, 0)
end

local function autonomy(ai)
    if not ai:IsEventFlag(6752) then return false end
    if ai:GetStringIndexedNumber("EchoAutonomyReady") == 0 then
        ai:SetStringIndexedNumber("EchoAutonomyReady", 1)
        randomDelay(ai, 5, 11)
    end
    if ai:GetStringIndexedNumber("EchoRetaliating") == 1 then
        if not ai:IsEventFlag(6753) or ai:GetHp(TARGET_HOSTPLAYER) <= 0
            or ai:IsLadderAct(TARGET_SELF) or ai:IsAiJumping() then
            ai:SetStringIndexedNumber("EchoRetaliating", 0)
            randomDelay(ai, 8, 14)
            return false
        end
        if ai:IsEventFlag(6751) then
            ai:AddTopGoal(GOAL_COMMON_Wait, 0.3, TARGET_NONE)
        elseif ai:GetTimer(RETALIATION_TIMER) > 0 then
            if ai:GetDist(TARGET_HOSTPLAYER) > 2 then
                ai:AddTopGoal(GOAL_COMMON_ApproachTarget, 1, TARGET_HOSTPLAYER, 1.5, TARGET_HOSTPLAYER, false, -1)
            else
                retaliationAttack(ai)
            end
        else
            ai:SetStringIndexedNumber("EchoRetaliating", 0)
            randomDelay(ai, 10, 16)
            return false
        end
        return true
    end
    if not canWander(ai) or ai:GetTimer(IDLE_TIMER) > 0 then
        return false
    end
    local choice = ai:GetRandam_Int(1, 100)
    if choice <= 55 then
        local angle = ai:GetRandam_Int(-180, 180)
        local reach = ai:GetRandam_Float(1.2, 3.0)
        ai:SetAIFixedMoveTargetSpecifyAngle(TARGET_SELF, angle, reach, AI_SPA_DIR_TYPE_TargetF)
        if ai:CheckDoesExistPath(POINT_AI_FIXED_POS, AI_DIR_TYPE_F, 0) then
            ai:SetStringIndexedNumber("EchoRandomActive", 1)
            randomDelay(ai, 8, 16)
            ai:AddTopGoal(GOAL_COMMON_ApproachTarget, ai:GetRandam_Float(2, 4), POINT_AI_FIXED_POS, 0.2, TARGET_SELF, true, -1)
            return true
        end
        randomDelay(ai, 2, 4)
        return false
    elseif choice <= 80 then
        local gestures = {0, 2, 3, 7, 8, 9, 24, 25, 30, 60, 70, 71}
        local gesture = gestures[ai:GetRandam_Int(1, table.getn(gestures))]
        ai:SetStringIndexedNumber("EchoRandomActive", 1)
        randomDelay(ai, 10, 20)
        ai:AddTopGoal(GOAL_COMMON_WaitWithAnime, 0.3, 1000 + gesture, TARGET_NONE)
        return true
    else
        ai:SetStringIndexedNumber("EchoRandomActive", 1)
        randomDelay(ai, 6, 12)
        ai:AddTopGoal(GOAL_COMMON_Wait, ai:GetRandam_Float(2, 4), TARGET_NONE)
        return true
    end
end

local function setSearchDestination(ai)
    -- The ground ray alone does not guarantee a route from this companion.
    -- In particular a gate can admit the ray while the path ends on this side.
    local ray = ai:GetExistMeshOnLineDistSpecifyAngle(TARGET_HOSTPLAYER, 0, 30, AI_SPA_DIR_TYPE_TargetF)
    local reach = math.min(ray, 30)
    while reach > 2 do
        ai:SetAIFixedMoveTargetSpecifyAngle(TARGET_HOSTPLAYER, 0, reach, AI_SPA_DIR_TYPE_TargetF)
        if ai:CheckDoesExistPath(POINT_AI_FIXED_POS, AI_DIR_TYPE_CENTER, 0) then
            return reach
        end
        ai:SetEventFlag(6804, true)
        if reach <= 3 then break end
        reach = math.max(3, reach - 3)
    end
    ai:SetEventFlag(6805, true)
    return 0
end

-- Agent commands are addressed by effects on this actor only. 14723 is a
-- damage-sensitive guard owned by the DLL. Revoking it also invalidates a
-- queued pulse which the AI has not consumed yet.
local function agentAllowed(ai, mode, action, running)
    return mode == 0 and ai:GetTeamType(TARGET_SELF) == 47
        and ai:HasSpecialEffectId(TARGET_SELF, 14723)
        -- The start menu is also the player's gesture picker. Block new
        -- actions there. Rust revokes the guard on actual inventory entry.
        and (running or not ai:IsEventFlag(6751)) and ai:GetHp(TARGET_HOSTPLAYER) > 0
        and not ai:IsLadderAct(TARGET_SELF) and not ai:IsAiJumping()
        and ai:GetStringIndexedNumber("EchoRetaliating") == 0
        and ((action >= 1 and action <= 4) or not ai:IsBattleState())
end

-- All bits, including the check bits, belong to the recipient. Only the
-- final pulse is observed. An incomplete packet cannot fall back to recall.
local function agentPacket(ai)
    local bits = 0
    for i = 0, 20 do
        local id = i < 11 and 13753 + i or 13810 + i - 11
        if ai:HasSpecialEffectId(TARGET_SELF, id) then bits = bits + 2 ^ i end
    end
    -- The game uses Lua 5.0. Keep remainder arithmetic compatible with it.
    local check = math.floor(bits / 262144)
    local payload = bits - check * 262144
    if check ~= 1 + payload - math.floor(payload / 7) * 7 then return nil end
    return payload
end

-- Actor-local packet. Only the recipient sees 13712 and its damage guard.
-- The four routing bits select a temporary acknowledgement flag, never a
-- recipient or a spell. The ID and memory slot share the position checksum.
local function castInterrupt(ai, goal, mode, activation)
    if ai:GetStringIndexedNumber("EchoCasting") ~= 0 then
        -- A replacement order may already have rearmed 14723 in this frame.
        -- Yield to its handler even if the old stop pulse was coalesced.
        if activation then
            for _, id in ipairs({13710, 13720, 13721, 13722, 13752, 14610, 14611, 14612}) do
                if ai:GetSpecialEffectActivateInterruptId(id) and ai:HasSpecialEffectId(TARGET_SELF, id) then
                    ai:SetStringIndexedNumber("EchoCasting", 0)
                    ai:SetStringIndexedNumber("EchoCastStep", 0)
                    return nil
                end
            end
        end
        if mode ~= 0 or not ai:HasSpecialEffectId(TARGET_SELF, 14723) or ai:IsInterupt(INTERUPT_Damaged) then
            ai:SetStringIndexedNumber("EchoCasting", 0)
            ai:SetStringIndexedNumber("EchoCastStep", 0)
            if mode == 0 then
                goal:ClearSubGoal()
                ai:Replaning()
                return true
            end
            return nil
        end
        if not activation or not ai:GetSpecialEffectActivateInterruptId(13712) then return false end
    end
    if not activation or not ai:GetSpecialEffectActivateInterruptId(13712)
        or not ai:HasSpecialEffectId(TARGET_SELF, 13712)
        or not agentAllowed(ai, mode, 2, false) then return nil end
    local payload = agentPacket(ai)
    if not payload then return nil end
    local slot = 0
    for i = 0, 3 do
        if ai:HasSpecialEffectId(TARGET_SELF, 13713 + i) then slot = slot + 2 ^ i end
    end
    if slot >= 10 or ai:IsEventFlag(6810 + slot) then return false end
    ai:SetStringIndexedNumber("EchoCastFlag", 6810 + slot)
    ai:SetStringIndexedNumber("EchoCastStep", payload + 1)
    ai:SetStringIndexedNumber("EchoCastEnemy", ai:HasSpecialEffectId(TARGET_SELF, 13717) and 1 or 0)
    ai:SetStringIndexedNumber("EchoCasting", 1)
    ai:SetStringIndexedNumber("EchoAgent", 0)
    ai:SetStringIndexedNumber("EchoFocus", 0)
    ai:SetStringIndexedNumber("EchoHealPending", 0)
    ai:SetStringIndexedNumber("EchoWeaponPending", 0)
    ai:SetStringIndexedNumber("EchoRegroup", 0)
    ai:SetStringIndexedNumber("EchoRandomActive", 0)
    goal:ClearSubGoal()
    ai:Replaning()
    return true
end

local function castGoal(ai, mode)
    if ai:GetStringIndexedNumber("EchoCasting") == 0 then return false end
    local payload = ai:GetStringIndexedNumber("EchoCastStep") - 1
    ai:SetStringIndexedNumber("EchoCastStep", 0)
    if not agentAllowed(ai, mode, 2, false) then
        ai:SetStringIndexedNumber("EchoCasting", 0)
        return false
    end
    if payload == 0 then
        ai:AddTopGoal(GOAL_COMMON_ApproachTarget, 1, TARGET_HOSTPLAYER, 0.9, TARGET_SELF, false, -1)
        return true
    end
    local flag = ai:GetStringIndexedNumber("EchoCastFlag")
    -- Replans never repeat a cast. Only Rust can ask for another equip step.
    if payload < 0 or ai:IsEventFlag(flag) then
        ai:AddTopGoal(GOAL_COMMON_Wait, 0.2, TARGET_NONE)
        return true
    end
    local spell = math.floor(payload / 16)
    local memory = payload - spell * 16
    local hostile = ai:GetStringIndexedNumber("EchoCastEnemy") == 1
    if memory >= 12 or spell <= 0 or ai:GetEquipMagicId(TARGET_SELF, memory) ~= spell
        or (hostile and (not ai:IsSearchTarget(TARGET_ENE_0) or ai:GetHp(TARGET_ENE_0) <= 0)) then
        ai:AddTopGoal(GOAL_COMMON_Wait, 0.2, TARGET_NONE)
        return true
    end
    local input, ready = equipSpell(ai, spell)
    if not input then
        ai:AddTopGoal(GOAL_COMMON_Wait, 0.2, TARGET_NONE)
        return true
    end
    if ready then
        ai:SetEventFlag(flag, true)
        ai:SetStringIndexedNumber("EchoWeaponTicks", 7)
        ai:SetStringIndexedNumber("EchoWeaponAttempts", 0)
        randomDelay(ai, 6, 12)
    end
    -- Give the native battle goal time to turn towards a newly assigned
    -- target before sending the selected hand's attack.
    ai:AddTopGoal(GOAL_COMMON_AttackTunableSpin, 3, input, hostile and TARGET_ENE_0 or TARGET_SELF, 999, hostile and 0.5 or 0, hostile and 12 or 0)
    return true
end

local function positionCommand(ai, inFlight)
    local payload = agentPacket(ai)
    if not payload then return 0 end
    if payload == 0 then return 3 end -- stay here
    if payload == 131072 then return 4 end -- inside the combat leash
    -- Only 13752 on the same active move can refresh a point. The reserved
    -- combat packet above has no steps. Ordinary moves retain their old form.
    local refresh = payload > 131072
    if refresh then
        if not inFlight then return 0 end
        payload = payload - 131072
    end
    local steps = math.floor(payload / 512)
    local angle = payload - steps * 512
    if angle >= 360 or steps < 1 or steps > 255 then return 0 end
    if angle > 180 then angle = angle - 360 end
    ai:SetStringIndexedNumber("EchoPositionAngle", angle)
    ai:SetStringIndexedNumber("EchoPositionSteps", steps)
    return 2, refresh
end

local function capturePosition(ai)
    -- The angle and distance refer to this instant's pose. Never defer a
    -- refresh to a later Logic call or recapture it after the actor moves.
    local steps = ai:GetStringIndexedNumber("EchoPositionSteps")
    if steps > 0 then
        ai:SetAIFixedMoveTargetSpecifyAngle(TARGET_SELF,
            ai:GetStringIndexedNumber("EchoPositionAngle"), steps / 5, AI_SPA_DIR_TYPE_TargetF)
        ai:SetStringIndexedNumber("EchoPositionSteps", 0)
    end
    return ai:CheckDoesExistPath(POINT_AI_FIXED_POS, AI_DIR_TYPE_CENTER, 0)
end

-- These IDs only drive this companion's NPC animation. The player input
-- path owns the group command flags, including for Point and Beckon.
local function agentGesture(action)
    return action == 20 or action == 22 or action == 23 or action == 60 or action == 92
end

local function agentRise(ai)
    if not ai:IsLadderAct(TARGET_SELF) and not ai:IsAiJumping() then
        ai:AddTopGoal(GOAL_COMMON_WaitWithAnime, 0.25, NPC_ATK_Up, TARGET_NONE)
        return true
    end
    return false
end

local function agentGoal(ai, mode)
    local action = ai:GetStringIndexedNumber("EchoAgent")
    if ai:GetStringIndexedNumber("EchoAgentRise") == 1 then
        ai:SetStringIndexedNumber("EchoAgentRise", 0)
        if ai:HasSpecialEffectId(TARGET_SELF, 14613) and agentRise(ai) and mode == 0 then
            return true
        end
    end
    if action == 0 then return false end
    if not agentAllowed(ai, mode, action, not agentGesture(action)) then
        ai:SetStringIndexedNumber("EchoAgent", 0)
        if action == -92 and ai:IsBattleState() and ai:HasSpecialEffectId(TARGET_SELF, 14723) then
            agentRise(ai)
        end
        return false
    end
    if action == 1 then
        local stop = 2 + 0.5 * extraSpace(ai)
        if ai:GetDist(TARGET_HOSTPLAYER) > stop then
            ai:AddTopGoal(GOAL_COMMON_ApproachTarget, 1, TARGET_HOSTPLAYER, stop, TARGET_SELF, false, -1)
            return true
        end
    elseif action == 2 then
        if capturePosition(ai) then
            ai:AddTopGoal(GOAL_COMMON_ApproachTarget, 1, POINT_AI_FIXED_POS, 0.35, TARGET_SELF, false, -1)
            return true
        end
    elseif action == 4 and combatTarget(ai, mode) then
        -- Rust checked both this actor and its target against the leash.
        -- Keep the ordinary weapon, spell and battle logic until recalled.
        return false
    elseif agentGesture(action) then
        ai:SetStringIndexedNumber("EchoAgent", action == 92 and -92 or -1)
        ai:AddTopGoal(GOAL_COMMON_WaitWithAnime, 0.3, 1000 + action, TARGET_NONE)
        return true
    end
    -- Already submitted the one-shot, or waiting for Rust's arrival check.
    ai:AddTopGoal(GOAL_COMMON_Wait, 0.3, TARGET_NONE)
    return true
end

local function agentInterrupt(ai, goal, mode, activation)
    local previous = ai:GetStringIndexedNumber("EchoAgent")
    -- Cancellation revokes 14723 immediately. The actor may still be in
    -- Rest's uninterruptible intro, so allow only this stand-up input.
    if activation and ai:GetSpecialEffectActivateInterruptId(14613)
        and ai:HasSpecialEffectId(TARGET_SELF, 14613) and ai:GetTeamType(TARGET_SELF) == 47
        and (previous == -92 or (previous == 0 and not ai:HasSpecialEffectId(TARGET_SELF, 14723))) then
        if mode ~= 0 or not ai:HasSpecialEffectId(TARGET_SELF, 14723) then
            ai:SetStringIndexedNumber("EchoAgent", 0)
        end
        ai:SetStringIndexedNumber("EchoAgentRise", 1)
        goal:ClearSubGoal()
        ai:Replaning()
        return true
    end
    if mode ~= 0 then
        -- Let the ordinary player command handle its own replan and flags.
        if previous ~= 0 then ai:SetStringIndexedNumber("EchoAgent", 0) end
        return nil
    end
    local action, refresh = 0, false
    if activation then
        if ai:GetSpecialEffectActivateInterruptId(13752) and ai:HasSpecialEffectId(TARGET_SELF, 13752)
            and agentAllowed(ai, mode, 2, previous >= 2 and previous <= 4) then
            action, refresh = positionCommand(ai, previous == 2 and not ai:IsInterupt(INTERUPT_Damaged))
        elseif ai:GetSpecialEffectActivateInterruptId(13720) and ai:HasSpecialEffectId(TARGET_SELF, 13720) then
            action = 1
        elseif ai:GetSpecialEffectActivateInterruptId(13721) and ai:HasSpecialEffectId(TARGET_SELF, 13721) then
            action = 22
        elseif ai:GetSpecialEffectActivateInterruptId(13722) and ai:HasSpecialEffectId(TARGET_SELF, 13722) then
            action = 60
        elseif ai:GetSpecialEffectActivateInterruptId(14610) and ai:HasSpecialEffectId(TARGET_SELF, 14610) then
            action = 20
        elseif ai:GetSpecialEffectActivateInterruptId(14611) and ai:HasSpecialEffectId(TARGET_SELF, 14611) then
            action = 23
        elseif ai:GetSpecialEffectActivateInterruptId(14612) and ai:HasSpecialEffectId(TARGET_SELF, 14612) then
            action = 92
        end
    end
    if action ~= 0 and agentAllowed(ai, mode, action, action >= 2 and action <= 4 and previous >= 2 and previous <= 4) then
        if action == previous and (action == 1 or action == 3 or action == 4) then return false end
        -- Let the current approach continue until its ordinary renewal.
        -- An unreachable refresh must clear the previous movement instead.
        if refresh and capturePosition(ai) then return false end
        ai:SetStringIndexedNumber("EchoAgent", action)
        -- A previous group order may have ended just before this pulse,
        -- without another native replan in between.
        ai:SetStringIndexedNumber("EchoOrder", 0)
        ai:SetStringIndexedNumber("EchoRandomActive", 0)
        ai:SetStringIndexedNumber("EchoWeaponPending", 0)
        ai:SetStringIndexedNumber("EchoSeekingSight", 0)
        ai:SetStringIndexedNumber("EchoHealPending", 0)
        ai:SetStringIndexedNumber("EchoRegroup", 0)
    elseif previous == 0 then
        return nil
    elseif not agentAllowed(ai, mode, previous, true) or ai:IsInterupt(INTERUPT_Damaged) then
        -- Includes the explicit stop pulse 13723 after 14723 was removed.
        -- Let agentGoal stand up before returning to native combat logic.
        if previous ~= -92 or not ai:IsBattleState() or not ai:HasSpecialEffectId(TARGET_SELF, 14723) then
            ai:SetStringIndexedNumber("EchoAgent", 0)
        end
    elseif previous == 4 then
        return nil
    else
        -- Keep the current goal through routine wake-ups. A delayed stop
        -- cannot cancel a new task while its guard is present.
        return false
    end
    goal:ClearSubGoal()
    ai:Replaning()
    return true
end

-- The DLL changes TARGET_ENE_0 on this actor only. Renewing the short lease
-- must not restart the current attack. A disconnected DLL cannot pin a goal.
-- The idle timer is free while the exclusive focus order suppresses wandering.
-- Do not touch common10000's damage or replan timers (14 and 15).
local FOCUS_TIMER = IDLE_TIMER
local function hasFocus(ai)
    if ai:GetStringIndexedNumber("EchoFocus") ~= 1 then return false end
    if ai:GetTimer(FOCUS_TIMER) > 0 then return true end
    -- A later random-delay timer must not revive an expired lease.
    ai:SetStringIndexedNumber("EchoFocus", 0)
    return false
end

local function focusInterrupt(ai, goal, mode, activation)
    if mode ~= 0 then
        ai:SetStringIndexedNumber("EchoFocus", 0)
        return nil
    end
    if not activation or ai:GetTeamType(TARGET_SELF) ~= 47 then return nil end
    if ai:GetSpecialEffectActivateInterruptId(13711) then
        if ai:GetStringIndexedNumber("EchoFocus") ~= 1 then return nil end
        ai:SetStringIndexedNumber("EchoFocus", 0)
    elseif ai:GetSpecialEffectActivateInterruptId(13710) and ai:HasSpecialEffectId(TARGET_SELF, 13710) then
        local continuing = hasFocus(ai)
        ai:SetTimer(FOCUS_TIMER, 1.25)
        ai:SetStringIndexedNumber("EchoFocus", 1)
        local pursuing = positionCommand(ai) == 2
        local wasPursuing = ai:GetStringIndexedNumber("EchoPursuit") == 1
        ai:SetStringIndexedNumber("EchoPursuit", pursuing and 1 or 0)
        if continuing and not pursuing and not wasPursuing then return false end
        ai:SetStringIndexedNumber("EchoRandomActive", 0)
        ai:SetStringIndexedNumber("EchoRegroup", 0)
        ai:SetStringIndexedNumber("EchoWeaponPending", 0)
    else
        return nil
    end
    goal:ClearSubGoal()
    ai:Replaning()
    return true
end

local function agentFocus(ai)
    if not hasFocus(ai) or ai:IsLadderAct(TARGET_SELF) or ai:IsAiJumping() then return false end
    if ai:GetStringIndexedNumber("EchoPursuit") == 1 then
        local steps = ai:GetStringIndexedNumber("EchoPositionSteps")
        if steps > 0 then
            ai:SetAIFixedMoveTargetSpecifyAngle(TARGET_SELF,
                ai:GetStringIndexedNumber("EchoPositionAngle"), steps / 5, AI_SPA_DIR_TYPE_TargetF)
            ai:SetStringIndexedNumber("EchoPositionSteps", 0)
        end
        if ai:CheckDoesExistPath(POINT_AI_FIXED_POS, AI_DIR_TYPE_CENTER, 0) then
            ai:AddTopGoal(GOAL_COMMON_ApproachTarget, 1, POINT_AI_FIXED_POS, 2, TARGET_SELF, false, -1)
        else
            ai:AddTopGoal(GOAL_COMMON_Wait, 0.3, TARGET_NONE)
        end
    elseif not ai:IsSearchTarget(TARGET_ENE_0) or ai:GetHp(TARGET_ENE_0) <= 0 then
        ai:AddTopGoal(GOAL_COMMON_Wait, 0.2, TARGET_NONE)
    elseif ai:GetDist(TARGET_ENE_0) > 16 or not ai:IsVisibleCurrTarget() then
        if ai:CheckDoesExistPath(TARGET_ENE_0, AI_DIR_TYPE_CENTER, 0) then
            ai:AddTopGoal(GOAL_COMMON_ApproachTarget, 1, TARGET_ENE_0, 2, TARGET_SELF, false, -1)
        else
            ai:AddTopGoal(GOAL_COMMON_Wait, 0.3, TARGET_NONE)
        end
    else
        -- Leave weapon, defensive action and spell selection to the native battle goal.
        ai:AddTopGoal(ai:GetExcelParam(AI_EXCEL_THINK_PARAM_TYPE__battleGoalID), -1)
    end
    return true
end

-- The DLL sends a per-actor lease only while the authenticated owner has
-- control. Timer 13 is otherwise used for retaliation, disabled on this actor.
-- 13703 permits the normal battle goal. 13718 reserves the actor for
-- an order or ceasefire. Neither enables roaming or automatic support.
local function exclusive(ai, mode)
    if ai:GetStringIndexedNumber("EchoExclusive") ~= 1 then return false end
    if mode == 0 and ai:GetTimer(RETALIATION_TIMER) > 0 then return true end
    ai:SetStringIndexedNumber("EchoExclusive", 0)
    return false
end

local function mayDefend(ai, mode)
    return ai:GetStringIndexedNumber("EchoDefend") == 1
        and ai:GetHp(TARGET_HOSTPLAYER) > 0 and combatTarget(ai, mode)
        and ai:IsVisibleCurrTarget() and not remoteEnemy(ai)
end

local function ownershipInterrupt(ai, mode, activation)
    if not activation or ai:GetTeamType(TARGET_SELF) ~= 47 then return nil end
    local defend = ai:GetSpecialEffectActivateInterruptId(13703) and ai:HasSpecialEffectId(TARGET_SELF, 13703)
    if mode == 0 and (defend or
        (ai:GetSpecialEffectActivateInterruptId(13718) and ai:HasSpecialEffectId(TARGET_SELF, 13718))) then
        local renew = exclusive(ai, mode)
        ai:SetTimer(RETALIATION_TIMER, 1.5)
        ai:SetStringIndexedNumber("EchoDefend", defend and 1 or 0)
        if renew then
            -- Keep a live battle goal across heartbeats but revoke it on
            -- an order, loss of sight, or a target leaving the combat leash.
            if ai:GetStringIndexedNumber("EchoNativeFight") ~= 1 or mayDefend(ai, mode) then
                return false
            end
            ai:SetStringIndexedNumber("EchoNativeFight", 0)
            return true
        end
        ai:SetStringIndexedNumber("EchoExclusive", 1)
        ai:SetStringIndexedNumber("EchoOrder", 0)
        for _, key in ipairs({"EchoRetaliating", "EchoRandomActive", "EchoWeaponPending",
                "EchoHealPending", "EchoSeekingSight", "EchoRegroup", "EchoLootTicket",
                "EchoGestureHolding", "EchoGestureInput"}) do
            ai:SetStringIndexedNumber(key, 0)
        end
    elseif ai:GetSpecialEffectActivateInterruptId(13719) and ai:HasSpecialEffectId(TARGET_SELF, 13719)
        and ai:GetStringIndexedNumber("EchoExclusive") == 1 then
        ai:SetStringIndexedNumber("EchoExclusive", 0)
        ai:SetStringIndexedNumber("EchoDefend", 0)
        ai:SetStringIndexedNumber("EchoNativeFight", 0)
        ai:SetStringIndexedNumber("EchoCasting", 0)
        ai:SetStringIndexedNumber("EchoAgent", 0)
        ai:SetStringIndexedNumber("EchoFocus", 0)
        ai:SetTimer(RETALIATION_TIMER, 0)
        return "release"
    else
        return nil
    end
    return true
end

function erEcho96720_Logic(ai)
    ai:AddObserveSpecialEffectAttribute(TARGET_SELF, 13703)
    ai:AddObserveSpecialEffectAttribute(TARGET_SELF, 13718)
    ai:AddObserveSpecialEffectAttribute(TARGET_SELF, 13719)
    ai:AddObserveSpecialEffectAttribute(TARGET_SELF, 13712)
    ai:AddObserveSpecialEffectAttribute(TARGET_SELF, 13710)
    ai:AddObserveSpecialEffectAttribute(TARGET_SELF, 13711)
    ai:AddObserveSpecialEffectAttribute(TARGET_SELF, 15459)
    ai:AddObserveSpecialEffectAttribute(TARGET_SELF, 15458)
    ai:AddObserveSpecialEffectAttribute(TARGET_SELF, 15502)
    ai:AddObserveSpecialEffectAttribute(TARGET_SELF, 15452)
    ai:AddObserveSpecialEffectAttribute(TARGET_SELF, 15514)
    ai:AddObserveSpecialEffectAttribute(TARGET_SELF, 15515)
    ai:AddObserveSpecialEffectAttribute(TARGET_SELF, 15513)
    ai:AddObserveSpecialEffectAttribute(TARGET_SELF, 13720)
    ai:AddObserveSpecialEffectAttribute(TARGET_SELF, 13721)
    ai:AddObserveSpecialEffectAttribute(TARGET_SELF, 13722)
    ai:AddObserveSpecialEffectAttribute(TARGET_SELF, 13723)
    ai:AddObserveSpecialEffectAttribute(TARGET_SELF, 14610)
    ai:AddObserveSpecialEffectAttribute(TARGET_SELF, 14611)
    ai:AddObserveSpecialEffectAttribute(TARGET_SELF, 14612)
    ai:AddObserveSpecialEffectAttribute(TARGET_SELF, 14613)
    ai:AddObserveSpecialEffectAttribute(TARGET_SELF, 13752)
    local mode = order(ai)
    ai:SetStringIndexedNumber("EchoNativeFight", 0)
    if castGoal(ai, mode) then return end
    if agentGoal(ai, mode) then return end
    if exclusive(ai, mode) then
        if agentFocus(ai) then return end
        if mayDefend(ai, mode) then
            ai:SetStringIndexedNumber("EchoNativeFight", 1)
            ai:AddTopGoal(ai:GetExcelParam(AI_EXCEL_THINK_PARAM_TYPE__battleGoalID), -1)
        else
            ai:AddTopGoal(GOAL_COMMON_Wait, 0.25, TARGET_NONE)
        end
        return
    end
    if mode == 0 and ai:GetStringIndexedNumber("EchoRetaliating") == 1 and autonomy(ai) then
        return
    end
    local gesture = ai:GetStringIndexedNumber("EchoGestureInput")
    if gesture ~= 0 then
        ai:SetStringIndexedNumber("EchoGestureInput", 0)
        if not ai:IsLadderAct(TARGET_SELF) and not ai:IsAiJumping() then
            if gesture == -1 then
                ai:SetStringIndexedNumber("EchoGestureHolding", 0)
                -- A short movement input asks HKS to play the gesture's own ending.
                ai:AddTopGoal(GOAL_COMMON_WaitWithAnime, 0.25, NPC_ATK_Up, TARGET_NONE)
                if mode == 0 then return end
            elseif mode == 0 and canGesture(ai) and ai:HasSpecialEffectId(TARGET_SELF, 14010) then
                -- Same NPC action as the game's event request 80 in common10000.
                ai:SetStringIndexedNumber("EchoGestureHolding", 1)
                ai:AddTopGoal(GOAL_COMMON_WaitWithAnime, 0.3, 1000 + gesture - 1, TARGET_NONE)
                return
            end
        end
    end
    if ai:GetStringIndexedNumber("EchoGestureHolding") == 1 then
        if mode == 0 and ai:HasSpecialEffectId(TARGET_SELF, 14010) then
            -- Let HKS keep the pose. An ordinary follow or combat replan can
            -- otherwise send movement input and make this actor stand early.
            ai:AddTopGoal(GOAL_COMMON_Wait, 0.3, TARGET_NONE)
            return
        end
        ai:SetStringIndexedNumber("EchoGestureHolding", 0)
    end
    local changed = ai:GetStringIndexedNumber("EchoOrder") ~= mode
    ai:SetStringIndexedNumber("EchoOrder", mode)
    if ownsLoot(ai) and canLoot(ai, mode) then
        if ai:GetStringIndexedNumber("EchoLootPlan") == 1 then
            ai:SetStringIndexedNumber("EchoLootPlan", 0)
            local angle = readFlagNumber(ai, 6775, 9) - 180
            local distance = readFlagNumber(ai, 6784, 8) / 10
            ai:SetAIFixedMoveTargetSpecifyAngle(TARGET_SELF, angle, distance, AI_SPA_DIR_TYPE_TargetF)
        end
        if ai:IsEventFlag(6773) then
            ai:AddTopGoal(GOAL_COMMON_Wait, 0.25, TARGET_NONE)
        else
            ai:AddTopGoal(GOAL_COMMON_ApproachTarget, 2, POINT_AI_FIXED_POS, 0.65, TARGET_SELF, true, -1)
        end
        ai:SetEventFlag(6774, true)
        return
    end
    if ownsLoot(ai) then ai:SetEventFlag(6774, false) end
    ai:SetStringIndexedNumber("EchoLootTicket", 0)
    if changed then
        ai:SetStringIndexedNumber("EchoWeaponPending", 0)
        ai:SetStringIndexedNumber("EchoHealPending", 0)
        ai:SetStringIndexedNumber("EchoSeekingSight", 0)
        ai:SetStringIndexedNumber("EchoRegroup", 0)
    end
    if supportAction(ai, mode) then
        return
    elseif mode == 0 and agentFocus(ai) then
        return
    elseif regroup(ai, mode) then
        return
    elseif not changed and pursueUnseen(ai, mode) then
        return
    elseif weaponChange(ai, mode) then
        return
    end
    if mode ~= 0 then
        ai:SetStringIndexedNumber("EchoRetaliating", 0)
        ai:SetStringIndexedNumber("EchoRandomActive", 0)
    end
    if mode == 0 then
        if autonomy(ai) then return end
        ai:SetStringIndexedNumber("EchoRandomActive", 0)
        if combatTarget(ai, mode) and remoteEnemy(ai) then
            ai:AddTopGoal(GOAL_COMMON_Wait, 0.5, TARGET_NONE)
            return
        end
        common10000_Logic(ai)
        return
    end

    if changed then ai:SetEventFlag(6736, true) end
    if mode == 4 or mode == 5 then
        if changed then ai:SetTimer(IDLE_TIMER, 0.75) end
        ai:SetStringIndexedNumber("EchoEngaged", 1)
        if ai:IsLadderAct(TARGET_SELF) or ai:IsAiJumping() then
            COMMON_EasySetup_Initial(ai)
        elseif acquiringFocus(ai, mode) then
            ai:AddTopGoal(GOAL_COMMON_Wait, 0.25, TARGET_SELF)
        elseif ai:IsSearchTarget(TARGET_ENE_0) and ai:GetHp(TARGET_ENE_0) > 0 then
            if ai:GetDist(TARGET_ENE_0) > 18 then
                ai:AddTopGoal(GOAL_COMMON_ApproachTarget, 1, TARGET_ENE_0, 14, TARGET_ENE_0, false, -1)
            else
                ai:SetEventFlag(6737, true)
                ai:AddTopGoal(ai:GetExcelParam(AI_EXCEL_THINK_PARAM_TYPE__battleGoalID), -1)
            end
        else
            ai:AddTopGoal(GOAL_COMMON_Wait, 0.2, TARGET_NONE)
        end
        return
    end
    if mode ~= 2 and changed then
        ai:SetStringIndexedNumber("EchoEngaged", 0)
        -- TargetF at zero degrees is the host character's forward. Sample it
        -- once for this order so subsequent turns do not steer the fixed point.
        local reach = setSearchDestination(ai)
        if reach > 2 then
            -- With an obtuse angle at the endpoint, this companion has already
            -- passed it along the command ray. Walking to it would reverse course.
            local hostToEnd = ai:GetDistAtoB(TARGET_HOSTPLAYER, POINT_AI_FIXED_POS)
            local selfToEnd = ai:GetDistAtoB(TARGET_SELF, POINT_AI_FIXED_POS)
            local hostToSelf = ai:GetDistAtoB(TARGET_HOSTPLAYER, TARGET_SELF)
            if hostToEnd > 0 and selfToEnd >= 0 and hostToSelf >= 0
                and hostToSelf ^ 2 > hostToEnd ^ 2 + selfToEnd ^ 2 then
                reach = 0
                ai:SetEventFlag(6803, true)
            else
                ai:SetEventFlag(6802, true)
            end
        end
        ai:SetStringIndexedNumber("EchoReach", reach)
    end
    if ai:IsLadderAct(TARGET_SELF) or ai:IsAiJumping() then
        COMMON_EasySetup_Initial(ai)
        return
    end
    local reach = ai:GetStringIndexedNumber("EchoReach")
    local enemyOffset = -1
    if mode ~= 2 and reach > 2 and ai:IsSearchTarget(TARGET_ENE_0) then
        enemyOffset = ai:GetDistAtoB(TARGET_ENE_0, POINT_AI_FIXED_POS)
    end
    if mode == 2 then
        if ai:GetStringIndexedNumber("EchoWarp") == 1 then
            ai:SetStringIndexedNumber("EchoWarp", 0)
            if ai:GetDist(TARGET_HOSTPLAYER) > 3 and not ai:IsLadderAct(TARGET_HOSTPLAYER) then
                ai:SetEventFlag(6738, true)
                ai:AddTopGoal(GOAL_COMMON_ToTargetWarp, 2, TARGET_HOSTPLAYER, AI_DIR_TYPE_B, 1.5, TARGET_HOSTPLAYER)
                return
            end
        end
        local stop = 2 + 0.5 * extraSpace(ai)
        if ai:GetDist(TARGET_HOSTPLAYER) > stop then
            ai:AddTopGoal(GOAL_COMMON_ApproachTarget, 2, TARGET_HOSTPLAYER, stop, TARGET_SELF, false, -1)
        else
            ai:AddTopGoal(GOAL_COMMON_Wait, 0.3, TARGET_NONE)
        end
    elseif reach <= 2 then
        -- No forward destination for this companion on this order.
        ai:AddTopGoal(GOAL_COMMON_Wait, 0.3, TARGET_NONE)
    elseif enemyOffset >= 0 and enemyOffset <= reach then
        if ai:GetStringIndexedNumber("EchoEngaged") == 0 then
            if ai:GetDist(TARGET_ENE_0) > 2 then
                ai:AddTopGoal(GOAL_COMMON_ApproachTarget, 1, TARGET_ENE_0, 1.5, TARGET_ENE_0, false, -1)
            else
                ai:SetStringIndexedNumber("EchoEngaged", 1)
                ai:SetEventFlag(6737, true)
                -- The native battle goal checks CanShootMagicByType for the
                -- current casting weapon before choosing a spell.
                ai:AddTopGoal(ai:GetExcelParam(AI_EXCEL_THINK_PARAM_TYPE__battleGoalID), -1)
            end
        elseif ai:IsBattleState() or ai:GetDist(TARGET_ENE_0) <= 3 then
            ai:SetEventFlag(6737, true)
            ai:AddTopGoal(ai:GetExcelParam(AI_EXCEL_THINK_PARAM_TYPE__battleGoalID), -1)
        else
            ai:AddTopGoal(GOAL_COMMON_ApproachTarget, 1, TARGET_ENE_0, 2, TARGET_ENE_0, false, -1)
        end
    elseif ai:GetDist(POINT_AI_FIXED_POS) > 2 then
        ai:SetStringIndexedNumber("EchoEngaged", 0)
        ai:AddTopGoal(GOAL_COMMON_ApproachTarget, 1, POINT_AI_FIXED_POS, 1.5, TARGET_SELF, false, -1)
    else
        ai:AddTopGoal(GOAL_COMMON_Wait, 0.3, TARGET_NONE)
    end
end

function erEcho96720_Interupt(ai, goal)
    local mode = order(ai)
    local changed = mode ~= ai:GetStringIndexedNumber("EchoOrder")
    local activation = ai:IsInterupt(INTERUPT_ActivateSpecialEffect)
    -- The engine can batch a lease change with its first command. Apply
    -- ownership first, then let the command request the single replan.
    local lease = ownershipInterrupt(ai, mode, activation)
    if lease ~= "release" then
        local result = castInterrupt(ai, goal, mode, activation)
        if result == nil then result = focusInterrupt(ai, goal, mode, activation) end
        if result == nil then result = agentInterrupt(ai, goal, mode, activation) end
        if result or (result == false and not lease) then return result end
    end
    if lease then
        goal:ClearSubGoal()
        ai:Replaning()
        return true
    end
    if exclusive(ai, mode) then return false end
    local warp = mode == 2 and activation and ai:GetSpecialEffectActivateInterruptId(15452)
    local stalled = mode == 0 and not changed and activation and ai:GetSpecialEffectActivateInterruptId(15452)
        and not ai:IsEventFlag(6772) and ai:GetStringIndexedNumber("EchoRegroup") ~= 0
        and needsRegroup(ai, mode) and not ai:IsLadderAct(TARGET_HOSTPLAYER)
    local caster = activation and ai:GetSpecialEffectActivateInterruptId(15458)
    local wake = caster or (activation and ai:GetSpecialEffectActivateInterruptId(15502))
    local lootOwner = ownsLoot(ai)
    local lootStart = mode == 0 and activation and ai:GetSpecialEffectActivateInterruptId(15452)
        and ai:IsEventFlag(6772) and canLoot(ai, mode)
        and (lootOwner or not ai:IsEventFlag(6773))
    local lootInterrupted = ai:GetStringIndexedNumber("EchoLootTicket") ~= 0
        and (not lootOwner or not canLoot(ai, mode)
            or ai:IsInterupt(INTERUPT_FindEnemy) or ai:IsInterupt(INTERUPT_Damaged))
    local retaliation = mode == 0 and activation and ai:GetSpecialEffectActivateInterruptId(15513)
        and ai:IsEventFlag(6752) and ai:IsEventFlag(6753) and not ai:IsEventFlag(6751)
    local retaliationCancelled = ai:GetStringIndexedNumber("EchoRetaliating") == 1
        and (not ai:IsEventFlag(6752) or not ai:IsEventFlag(6753) or ai:IsEventFlag(6751))
    local randomInterrupted = ai:GetStringIndexedNumber("EchoRandomActive") == 1
        and ai:GetStringIndexedNumber("EchoRetaliating") == 0
        and (ai:IsInterupt(INTERUPT_FindEnemy) or ai:IsInterupt(INTERUPT_Damaged)
            or not canWander(ai))
    local focusing = mode == 0 and hasFocus(ai)
    local idleDue = mode == 0 and wake and not lootOwner and not focusing and canWander(ai)
        and ai:GetStringIndexedNumber("EchoRetaliating") == 0
        and ai:GetStringIndexedNumber("EchoGestureHolding") == 0
        and ai:GetTimer(IDLE_TIMER) <= 0
    local heal = activation and ai:GetSpecialEffectActivateInterruptId(15459)
        and not changed and not retaliation and canSupport(ai, mode)
    if wake then trackFight(ai, mode, true) end
    local follow = wake and not heal and not lootOwner and not focusing and needsRegroup(ai, mode)
    local remaining = ai:GetStringIndexedNumber("EchoRegroup")
    local startFollow = follow and remaining <= 1
    if follow and not startFollow then
        ai:SetStringIndexedNumber("EchoRegroup", remaining - 1)
    end
    local lostSight = not changed and not heal and not follow and not focusing and (wake or ai:IsInterupt(INTERUPT_LoseSightTarget))
        and ai:GetStringIndexedNumber("EchoSeekingSight") == 0 and behindCover(ai, mode)
    local weaponDue = wake and not changed and not retaliation and not heal and not follow and not focusing
        and planWeaponChange(ai, mode, caster)
    local gesture = 0
    if activation and ai:GetTeamType(TARGET_SELF) == 47 then
        if ai:GetSpecialEffectActivateInterruptId(15514) and ai:IsEventFlag(6750) then
            gesture = -1
        elseif mode == 0 and ai:GetSpecialEffectActivateInterruptId(15515)
            and canGesture(ai) and not ai:IsLadderAct(TARGET_SELF) and not ai:IsAiJumping() then
            -- Only the signaled actor reads the DLL's gesture number.
            for i = 0, 9 do
                if ai:IsEventFlag(6740 + i) then gesture = gesture + 2 ^ i end
            end
        end
    end
    if (lootOwner and (gesture ~= 0 or retaliation)) or (lootInterrupted and not lootStart) then
        if lootOwner then ai:SetEventFlag(6774, false) end
        ai:SetStringIndexedNumber("EchoLootTicket", 0)
    elseif lootStart then
        ai:SetStringIndexedNumber("EchoLootTicket", lootTicket(ai))
        ai:SetStringIndexedNumber("EchoRandomActive", 0)
        if not ai:IsEventFlag(6773) then
            ai:SetStringIndexedNumber("EchoLootPlan", 1)
        end
    end
    if warp or stalled or lootStart or lootInterrupted or retaliation or retaliationCancelled or randomInterrupted or idleDue or weaponDue
        or gesture ~= 0 or changed or heal or lostSight or startFollow then
        ai:SetStringIndexedNumber("EchoFollowStalled", stalled and 1 or 0)
        ai:SetStringIndexedNumber("EchoHealPending", heal and gesture == 0 and 1 or 0)
        if heal then ai:SetStringIndexedNumber("EchoRandomActive", 0) end
        ai:SetStringIndexedNumber("EchoWeaponPending", weaponDue and 1 or 0)
        if gesture ~= 0 then ai:SetStringIndexedNumber("EchoGestureInput", gesture) end
        if retaliation then
            ai:SetStringIndexedNumber("EchoGestureInput", 0)
            ai:SetStringIndexedNumber("EchoGestureHolding", 0)
            ai:SetStringIndexedNumber("EchoRetaliating", 1)
            ai:SetStringIndexedNumber("EchoRandomActive", 0)
            ai:SetTimer(RETALIATION_TIMER, 4)
        elseif retaliationCancelled then
            ai:SetStringIndexedNumber("EchoRetaliating", 0)
        elseif randomInterrupted then
            ai:SetStringIndexedNumber("EchoRandomActive", 0)
            randomDelay(ai, 6, 12)
        end
        if warp then ai:SetStringIndexedNumber("EchoWarp", 1)
        else ai:SetStringIndexedNumber("EchoWarp", 0) end
        goal:ClearSubGoal()
        ai:Replaning()
        return true
    end
    return false
end
